"""Build the tested ReadingDesk patch offline and check both UI stacks on a disposable API 35 emulator."""
import argparse
from contextlib import contextmanager
import hashlib
import inspect
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'adapters/android'))
from common import canonical, git, read, save
from gradle_runner import _paths, _profile

PACKAGE = 'example.polyflow.mixedtabs'
SCENES = ('01-home', '02-favorites', '03-return-home', '04-guide', '05-guide-detail', '06-return-from-guide')
COMPOSE_SCENES = (*SCENES, '07-select-after-guide')
TABS = ['首页', '发现', '收藏']
DETAIL = '从首页顶部的栏目切换阅读内容。'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def plain(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1,
            '证据必须是独立的普通文件：' + path.name)
    return path.read_bytes()


@contextmanager
def candidate(experiment, variant, checkout=False):
    require(variant in ('before', 'after'), '未知实验组别。')
    manifest = read(experiment / 'experiment.json')
    job_id = manifest['jobs'][variant]
    require(str(uuid.UUID(job_id)) == job_id, '任务编号无效。')
    job = experiment / variant / 'jobs' / job_id
    android = job / 'artifacts/android'
    patch = plain(android / 'change.patch')
    sha = digest(patch)
    evidence = json.loads(plain(android / 'gradle-evidence.json'))
    base = manifest['base']
    change = digest(canonical({'base_commit': base, 'patch_sha256': sha}))
    require(re.fullmatch(r'[0-9a-f]{40,64}', base) and evidence['base_commit'] == base
            and evidence['change_id'] == change and evidence['checks']['passed'] is True,
            '源码补丁与 Gradle 证据不对应。')
    task, = evidence['tasks']
    green = task['candidate']
    require(task['task'] == ':app:testDebugUnitTest' and green['status'] == 'passed' and green['executed'] > 0
            and green['failures'] == green['skipped'] == 0 and green['artifact_dir'] == 'gradle/01/candidate'
            and green['xml_sha256'], '候选单元测试未提供完整通过证据。')
    for phase in ('baseline', 'candidate'):
        result = task[phase]
        require(result['artifact_dir'] == 'gradle/01/' + phase and result['xml_sha256'],
                '缺少本单基线或候选的 JUnit 报告。')
        for name, expected in result['xml_sha256'].items():
            require(re.fullmatch(r'junit-[1-9]\d*\.xml', name) and
                    digest(plain(android / result['artifact_dir'] / name)) == expected, 'JUnit 文件与作业不符。')
    with tempfile.TemporaryDirectory(prefix='mixed-tabs-apk-') as tmp:
        tree = Path(tmp).resolve() / 'project'
        git(experiment, 'clone', '--no-checkout', '--no-local', '--', str(experiment / 'project'), str(tree))
        git(tree, 'read-tree', base)
        git(tree, 'apply', '--cached', '--whitespace=nowarn', '-', data=patch)
        tree_id = git(tree, 'write-tree').stdout.decode().strip()
        if checkout:
            # Assemble only these tracked candidate files in the offline Gradle sandbox.
            git(tree, 'checkout-index', '--all')
        identity = dict(job=job_id, base=base, tree=tree_id, patch_sha256=sha, change_id=change)
        if manifest['example'] == 'compose-home':
            from android_context import LITERALS
            identity['example'] = 'compose-home'
            sources = git(tree, 'ls-tree', '-r', '--name-only', tree_id, '--', 'app/src/main').stdout.decode().splitlines()
            for source in sorted(p for p in sources if p.endswith('.kt')):
                body = git(tree, 'show', tree_id + ':' + source).stdout
                if re.search(r'\brole\s*=\s*Role\.Tab\b', LITERALS.sub(' ', body.decode())):
                    identity['tab_role'] = {'file': source, 'sha256': digest(body), 'role': 'Role.Tab'}
                    break
        yield tree, identity


def inspect_scene(scene, xml):
    doc = ET.fromstring(xml)
    nodes = [e for e in doc.iter('node') if e.get('package') == PACKAGE]
    labels = [e.get('text') for e in nodes if e.get('text')]
    if scene in ('04-guide', '05-guide-detail'):
        expected = ['阅读指南', '展开说明'] if scene == '04-guide' else ['阅读指南', '收起说明', DETAIL]
        require(all(label in labels for label in expected), scene + ' 缺少阅读指南内容。')
        return expected
    active = '收藏' if scene == '02-favorites' else '首页'
    buttons = [e for e in nodes if e.get('class') == 'android.widget.Button' and e.get('text') in TABS]
    require([e.get('text') for e in buttons] == TABS, '主 Tab 顺序不符。')
    require([e.get('text') for e in buttons if e.get('selected') == 'true'] == [active], '实际选中态不符。')
    heading = [e for e in nodes if e.get('resource-id') == PACKAGE + ':id/heading']
    require(len(heading) == 1 and heading[0].get('text') == active, '实际标题与选中栏目不符。')
    checks = [f'顶部 Tab 顺序为{"、".join(TABS)}', f'唯一选中按钮为{active}', f'内容区标题为{active}']
    if scene == '02-favorites':
        screen = doc.find(".//node[@resource-id='android:id/content']/node")
        require(screen is not None and [e.get('resource-id') for e in screen] ==
                [PACKAGE + ':id/' + name for name in ('tabs', 'heading', 'guide')]
                and not list(heading[0]) and sorted(labels) == sorted([*TABS, active, '阅读指南']),
                '无数据时，内容区出现了标题以外的组件。')
        checks.append('排除主导航及独立指南按钮后，内容区只有收藏标题')
    return checks


def labels_of(node):
    """Read displayed text and content descriptions, including descendants of merged controls."""
    return {value for child in node.iter('node') for key in ('text', 'content-desc')
            if (value := child.get(key, '').strip())}


def tagged(nodes, name):
    matches = [node for node in nodes if node.get('resource-id') in (name, PACKAGE + ':id/' + name)]
    require(len(matches) == 1, '找不到唯一可访问控件：' + name)
    return matches[0]


def inspect_compose_scene(scene, xml):
    nodes = [e for e in ET.fromstring(xml).iter('node') if e.get('package') == PACKAGE]
    if scene in ('04-guide', '05-guide-detail'):
        expanded = scene == '05-guide-detail'
        toggle = '收起说明' if expanded else '展开说明'
        require(labels_of(tagged(nodes, 'guide_title')) == {'阅读指南'}, '独立阅读指南标题不符。')
        button = tagged(nodes, 'guide_toggle')
        require(button.get('class') == 'android.widget.Button' and button.get('clickable') == 'true'
                and toggle in labels_of(button), '指南的 XML 按钮不符。')
        details = [n for n in nodes if n.get('resource-id') == PACKAGE + ':id/guide_detail']
        require((len(details) == 1 and labels_of(details[0]) == {DETAIL}) if expanded else not details,
                '指南展开状态与实际可见说明不符。')
        return ['阅读指南', toggle, DETAIL if expanded else '初始未显示说明正文']
    active = '收藏' if scene in ('02-favorites', '07-select-after-guide') else '首页'
    bar = tagged(nodes, 'tabs')
    # Compose may suppress the accessibility click action for the currently selected tab.
    controls = [n for n in bar.iter('node') if n.get('clickable') == 'true' or n.get('selected') == 'true']
    require([labels_of(n) for n in controls] == [{t} for t in TABS], 'Tab 的顺序、标签或可切换状态不符。')
    require([n for n in controls if n.get('selected') == 'true'] == [controls[TABS.index(active)]],
            '实际选中的 Tab 不符。')
    heading = tagged(nodes, 'heading')
    content = tagged(nodes, 'content')
    require(heading in content.iter('node') and labels_of(heading) == {active}, '栏目内容区标题不符。')
    require('阅读指南' in labels_of(tagged(nodes, 'guide')), '阅读指南入口缺失。')
    assertions = [f'Tab 顺序为{"、".join(TABS)}，其他 Tab 可点击', f'唯一选中 Tab 为{active}', f'内容区标题为{active}']
    if active == '收藏':
        # Accept layout wrappers between content and heading, but reject any sibling or extra leaf.
        leaves = [n for n in content.iter('node') if len(n) == 0]
        require(len(leaves) == 1 and leaves[0] in heading.iter('node') and labels_of(content) == {active}
                and not any(n.get('clickable') == 'true' or n.get('scrollable') == 'true' for n in content.iter()),
                '无数据收藏中出现了标题以外的组件。')
        assertions.append('收藏内容区只有标题，无其他可访问项目和滚动列表')
    return assertions


def assertion_program():
    """Freeze the standalone offline replay actually used for the Compose reference project."""
    preamble = ('"""Replay captured device assertions for the public Compose-home example."""\n'
                'import sys\nfrom pathlib import Path\nimport xml.etree.ElementTree as ET\n\n')
    constants = ''.join(f'{name} = {value!r}\n' for name, value in
                        [('PACKAGE', PACKAGE), ('SCENES', COMPOSE_SCENES), ('TABS', TABS), ('DETAIL', DETAIL)])
    definitions = '\n\n'.join(inspect.getsource(fn) for fn in (require, labels_of, tagged, inspect_compose_scene))
    entry = ("\nif __name__ == '__main__':\n    folder = Path(sys.argv[1])\n    for scene in SCENES:\n"
             "        print(scene, inspect_compose_scene(scene, (folder / (scene + '.xml')).read_bytes()))\n")
    return (preamble + constants + '\n\n' + definitions + entry).encode()


def checked_record(out, identity):
    record = json.loads(plain(out / 'device.json'))
    require(all(record[k] == v for k, v in identity.items()) and record['sdk'] == '35'
            and re.fullmatch(r'[0-9a-f]{64}', record['apk_sha256']), '设备回执对应其他 APK 来源或测试版本。')
    build_log = plain(out / 'assemble.log')
    require(b'BUILD SUCCESSFUL' in build_log and b':app:assembleDebug' in build_log, '缺少 APK 成功构建记录。')
    if 'build_log_sha256' in record:
        require(record['build_log_sha256'] == digest(build_log), 'APK 构建记录摘要不符。')
    if record.get('apk_file') == 'app-debug.apk' or (out / 'app-debug.apk').exists():
        require(digest(plain(out / 'app-debug.apk')) == record['apk_sha256'], '已留存 APK 的摘要不符。')
    captures = []
    compose = identity.get('example') == 'compose-home'
    scenes = COMPOSE_SCENES if compose else SCENES
    inspect_ui = inspect_compose_scene if compose else inspect_scene
    if compose:
        require(record.get('apk_file') == 'app-debug.apk', '反向示例须保留同一候选的 APK。')
        installed = json.loads(plain(out / 'runtime.json'))
        require(installed['installed_apk_sha256'] == record['apk_sha256']
                and installed['activities'] == {scene: 'example.mixedtabs.' + ('GuideActivity' if scene in
                    ('04-guide', '05-guide-detail') else 'MainActivity') for scene in scenes},
                '已安装的 APK 或实际前台页面不符。')
        require(record['runtime_sha256'] == digest(canonical(installed)), '设备运行记录摘要不符。')
        program = plain(out / 'replay_assertions.py')
        require(record['assertion_suite_sha256'] == digest(program), '设备断言程序的摘要不符。')
    for scene in scenes:
        xml, png = plain(out / (scene + '.xml')), plain(out / (scene + '.png'))
        require(png.startswith(b'\x89PNG\r\n\x1a\n'), '缺少场景截图。')
        captures.append(dict(scene=scene, assertions=inspect_ui(scene, xml),
                             xml_sha256=digest(xml), png_sha256=digest(png)))
    if 'captures' in record:
        require(record['captures'] == captures, '场景原始文件与设备回执的摘要不符。')
    if compose:
        log = plain(out / 'assertion-replay.txt')
        expected = ''.join(f"{entry['scene']} {entry['assertions']}\n" for entry in captures).encode()
        require(log == expected and digest(log) == record['assertion_replay_sha256'],
                '已执行的独立回放与实际页面层级不符。')
    return {**record, 'captures': captures, 'build_log_sha256': digest(build_log)}


def load_evidence(experiment, variant):
    experiment = Path(experiment).resolve(strict=True)
    with candidate(experiment, variant) as (_, identity):
        return checked_record(experiment / 'device' / variant, identity)


def assemble(tree, tools, out):
    sdk, java, deps, gradle, distribution = tools
    with tempfile.TemporaryDirectory(prefix='mixed-gradle-') as tmp:
        scratch = Path(tmp).resolve()
        writable = [scratch]
        for folder in (tree, tree / 'app'):
            for name in ('build', '.gradle', '.kotlin'):
                path = folder / name
                path.mkdir(exist_ok=True)
                writable.append(path)
        for name in ('tmp', 'home', 'gradle', 'android'):
            (scratch / name).mkdir()
        profile = scratch / 'profile.sb'
        profile.write_text(_profile([tree, sdk, java, deps, distribution], writable))
        env = dict(JAVA_HOME=str(java), ANDROID_HOME=str(sdk), ANDROID_SDK_ROOT=str(sdk),
                   GRADLE_RO_DEP_CACHE=str(deps.parent), GRADLE_USER_HOME=str(scratch / 'gradle'),
                   ANDROID_USER_HOME=str(scratch / 'android'), HOME=str(scratch / 'home'), TMPDIR=str(scratch / 'tmp'),
                   PATH=f'{java}/bin:/usr/bin:/bin:/usr/sbin:/sbin', LANG='en_US.UTF-8',
                   JAVA_TOOL_OPTIONS=f'-Duser.home={scratch}/home -Djava.io.tmpdir={scratch}/tmp -XX:-UsePerfData')
        cmd = ['/usr/bin/sandbox-exec', '-f', profile, gradle, '--offline', '--no-daemon', '--no-build-cache',
               '--no-configuration-cache', '--console=plain', '--max-workers=2', ':app:assembleDebug']
        with (out / 'assemble.log').open('wb') as log:
            subprocess.run(cmd, env=env, cwd=tree, stdout=log, stderr=log, check=True, timeout=300)
    apk = tree / 'app/build/outputs/apk/debug/app-debug.apk'
    return apk


def adb_cmd(args, timeout=40):
    return subprocess.run(list(map(str, args)), capture_output=True, check=True, timeout=timeout).stdout


def free_console_port():
    for port in range(5556, 5682, 2):
        try:
            with socket.socket() as a, socket.socket() as b:
                a.bind(('127.0.0.1', port))
                b.bind(('127.0.0.1', port + 1))
            return port
        except OSError:
            continue
    raise ValueError('没有可用的模拟器端口。')


@contextmanager
def fresh_emulator(sdk):
    arch = 'arm64-v8a' if platform.machine() == 'arm64' else 'x86_64'
    image = f'system-images/android-35/google_apis_playstore/{arch}/'
    require((sdk / image / 'system.img').is_file(), '缺少 Android 35 Google Play 模拟器镜像：' + arch)
    with tempfile.TemporaryDirectory(prefix='mixed-tabs-avd-') as tmp:
        avds = Path(tmp).resolve()
        name = 'PolyflowTabs' + uuid.uuid4().hex
        folder = avds / (name + '.avd')
        folder.mkdir()
        (avds / (name + '.ini')).write_text(f'avd.ini.encoding=UTF-8\npath={folder}\ntarget=android-35\n')
        (folder / 'config.ini').write_text(
            f'avd.name={name}\nimage.sysdir.1={image}\nabi.type={arch}\nhw.cpu.arch={"arm64" if arch == "arm64-v8a" else arch}\n'
            'hw.cpu.ncore=2\nhw.ramSize=2048\nhw.lcd.width=720\nhw.lcd.height=1280\nhw.lcd.density=320\n'
            'disk.dataPartition.size=2G\nPlayStore.enabled=true\ntag.id=google_apis_playstore\n')
        env = {**os.environ, 'ANDROID_AVD_HOME': str(avds), 'ANDROID_SDK_ROOT': str(sdk),
               'ANDROID_EMULATOR_HOME': str(avds)}
        port = free_console_port()
        adb = [sdk / 'platform-tools/adb', '-s', f'emulator-{port}']
        cmd = [sdk / 'emulator/emulator', '-avd', name, '-port', str(port), '-no-window', '-no-snapshot',
               '-no-boot-anim', '-no-audio', '-no-metrics', '-gpu', 'swiftshader_indirect']
        with (avds / 'emulator.log').open('wb') as log:
            proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 240
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        ready = adb_cmd([*adb, 'shell', 'getprop', 'sys.boot_completed']).strip() == b'1'
                        if ready and name.encode() in adb_cmd([*adb, 'emu', 'avd', 'name']).splitlines():
                            break
                    except subprocess.SubprocessError:
                        pass
                    time.sleep(2)
                else:
                    raise ValueError('专用模拟器未能确认启动。')
                yield adb
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=15)


def exercise(adb, apk, out, compose=False):
    adb_cmd([*adb, 'install', '-t', apk], timeout=120)
    if compose:
        installed = adb_cmd([*adb, 'shell', 'pm', 'path', PACKAGE]).decode().strip()
        require(installed.startswith('package:/data/app/') and installed.endswith('/base.apk')
                and '\n' not in installed, '模拟器没有返回唯一的安装包。')
        runtime = {'installed_apk_sha256': adb_cmd([*adb, 'shell', 'sha256sum', installed[8:]]).decode().split()[0],
                   'activities': {}}
    adb_cmd([*adb, 'shell', 'input', 'keyevent', '82'])
    adb_cmd([*adb, 'shell', 'am', 'start', '-W', '-n', PACKAGE + '/example.mixedtabs.MainActivity'])
    scenes = COMPOSE_SCENES if compose else SCENES
    actions = ('收藏', '首页', '阅读指南', '展开说明', 'back', *(('收藏', None) if compose else (None,)))
    for scene, action in zip(scenes, actions):
        for attempt in range(5):
            adb_cmd([*adb, 'shell', 'uiautomator', 'dump', '/sdcard/mixed-tabs.xml'])
            xml = adb_cmd([*adb, 'exec-out', 'cat', '/sdcard/mixed-tabs.xml'])
            try:
                (inspect_compose_scene if compose else inspect_scene)(scene, xml)
                break
            except ValueError:
                if attempt == 4:
                    (out / (scene + '.xml')).write_bytes(xml)
                    (out / (scene + '.png')).write_bytes(adb_cmd([*adb, 'exec-out', 'screencap', '-p']))
                    raise
                time.sleep(1)
        (out / (scene + '.xml')).write_bytes(xml)
        (out / (scene + '.png')).write_bytes(adb_cmd([*adb, 'exec-out', 'screencap', '-p']))
        if compose:
            activities = adb_cmd([*adb, 'shell', 'dumpsys', 'activity', 'activities']).decode()
            component = re.search(r'(?:topResumedActivity|mResumedActivity)[^\n]*?'
                                  + re.escape(PACKAGE) + r'/([.\w]+)', activities)
            require(component is not None, '模拟器未报告本应用的前台 Activity。')
            runtime['activities'][scene] = component[1]
        if action == 'back':
            adb_cmd([*adb, 'shell', 'input', 'keyevent', '4'])
        elif action:
            buttons = [e for e in ET.fromstring(xml).iter('node') if e.get('package') == PACKAGE
                       and e.get('clickable') == 'true' and action in labels_of(e)]
            require(len(buttons) == 1, '找不到唯一可点击的操作：' + action)
            button = buttons[0]
            x, y, right, bottom = map(int, re.findall(r'\d+', button.get('bounds')))
            adb_cmd([*adb, 'shell', 'input', 'tap', str((x + right)//2), str((y + bottom)//2)])
    if compose:
        save(out / 'runtime.json', runtime)


def verify_candidate(experiment, variant, modules_cache=None, *, replay_to=None):
    experiment = Path(experiment).resolve(strict=True)
    dest = Path(replay_to).resolve() if replay_to else experiment / 'device' / variant
    if dest.exists():
        require(not replay_to, '重新执行须使用新的设备输出目录。')
        return load_evidence(experiment, variant)
    require(platform.system() == 'Darwin', '离线 Gradle 沙箱需要 macOS。')
    with candidate(experiment, variant, checkout=True) as (tree, identity):
        config = json.loads(plain(experiment / variant / 'config.json'))
        cache = modules_cache or config.get('readonly_modules_cache')
        tools = _paths(tree, {**({'readonly_modules_cache': str(cache)} if cache else {}), 'gradle_version': '8.13'})
        dest.parent.mkdir(exist_ok=True)
        require(dest.parent.resolve() == dest.parent, '设备输出目录不能是链接。')
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            out = Path(tmp) / 'record'
            out.mkdir()
            apk = assemble(tree, tools, out)
            apk_sha = digest(apk.read_bytes())
            shutil.copyfile(apk, out / 'app-debug.apk')
            compose = identity.get('example') == 'compose-home'
            try:
                with fresh_emulator(tools[0]) as adb:
                    exercise(adb, apk, out, compose)
                    sdk_level = adb_cmd([*adb, 'shell', 'getprop', 'ro.build.version.sdk']).decode().strip()
            except (ValueError, subprocess.SubprocessError):
                failed = dest.parent / (variant + '-device-failed-' + uuid.uuid4().hex[:8])
                os.rename(out, failed)
                print('本次设备运行的已采集材料：', failed, file=sys.stderr)
                raise
            record = {**identity, 'apk_file': 'app-debug.apk', 'apk_sha256': apk_sha, 'sdk': sdk_level, 'tab_order': TABS,
                      'verified_selected_states': ['首页', '收藏', '首页'], 'empty_favorites_shows_heading_only': True,
                      'home_heading': '首页', 'favorites_heading': '收藏', 'guide_detail': DETAIL, 'returned_home': True}
            if compose:
                program = assertion_program()
                record['verified_selected_states'].append('收藏')
                (out / 'replay_assertions.py').write_bytes(program)
                record['assertion_suite_sha256'] = digest(program)
                record['runtime_sha256'] = digest(canonical(read(out / 'runtime.json')))
                replay = subprocess.run([sys.executable, '-I', '-B', out / 'replay_assertions.py', out],
                                        check=True, capture_output=True, timeout=30)
                (out / 'assertion-replay.txt').write_bytes(replay.stdout)
                record['assertion_replay_sha256'] = digest(replay.stdout)
            save(out / 'device.json', record)
            validated = checked_record(out, identity)
            save(out / 'device.json', validated)
            favorites = next(row for row in validated['captures'] if row['scene'] == '02-favorites')
            save(out / 'content-assertion.json', favorites)
            os.rename(out, dest)
            return validated


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('experiment', type=Path)
    parser.add_argument('variant', choices=['before', 'after'])
    parser.add_argument('--modules-cache', type=Path)
    parser.add_argument('--verify-only', action='store_true', help='只复核留存的本次设备证据')
    parser.add_argument('--replay-to', type=Path, help='重新构建、启动独立设备并将回放保存到新的目录')
    args = parser.parse_args()
    if args.verify_only and args.replay_to:
        parser.error('--verify-only 和 --replay-to 只能选一个')
    result = load_evidence(args.experiment, args.variant) if args.verify_only else verify_candidate(
        args.experiment, args.variant, args.modules_cache, replay_to=args.replay_to)
    print(json.dumps(result, ensure_ascii=False, indent=2))
