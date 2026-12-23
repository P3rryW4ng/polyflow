"""An offline, macOS-only Kotlin/JVM slice. No project checkout or build scripts."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time

from common import canonical, safe_path, save


# The compiler and the test process have distinct classpaths. Do not resolve
# dependencies from project files, network registries or arbitrary cache JARs.
KOTLIN = "2.2.21"
JUNIT = "4.13.2"
SDK = Path("/Applications/Android Studio.app/Contents/jbr/Contents/Home")
PINNED = (
    ("org.jetbrains.kotlin","kotlin-stdlib",KOTLIN,"6558a3d233da56a20934b32159f9db5f86ed5816ef098f78a2c223dc6abb79dd"),
    ("org.jetbrains.kotlin","kotlin-compiler-embeddable",KOTLIN,"9588fa696ac5507af764fd5660df6894185e12704ec1bc3f5cb772af4987f295"),
    ("org.jetbrains.kotlin","kotlin-daemon-embeddable",KOTLIN,"91c0673c22e44b054ae0314d323860ebe1f3aff3f0ebc74fff82c4733dde09be"),
    ("org.jetbrains.kotlin","kotlin-script-runtime",KOTLIN,"2b1519b427b514d1536c1b425674b03fe914af637924028e9959c6625442df51"),
    ("org.jetbrains.kotlin","kotlin-reflect","1.6.10","3277ac102ae17aad10a55abec75ff5696c8d109790396434b496e75087854203"),
    ("org.jetbrains.kotlinx","kotlinx-coroutines-core-jvm","1.8.0","9860906a1937490bf5f3b06d2f0e10ef451e65b95b269f22daf68a3d1f5065c5"),
    ("org.jetbrains","annotations","13.0","ace2a10dc8e2d5fd34925ecac03e4988b2c0f851650c94b8cef49ba1bd111478"),
    ("junit","junit",JUNIT,"8e495b634469d64fb8acfa3495a065cbacc8a0fff55ce1e31007be4c16dc57d3"),
    ("org.hamcrest","hamcrest-core","1.3","66fdef91e9739348df7a096aa384a5685f4e875584cce89386a7a47251c4d8e9"),
)


def _tools():
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise ValueError("离线 Kotlin 检查需要 macOS sandbox-exec。")
    java = SDK.resolve()
    if not (java/"bin/java").is_file() or not (java/"bin/javac").is_file():
        raise ValueError("缺少本地 Android Studio JBR。")
    release = (java/"release").read_text()
    version = re.search(r'^JAVA_VERSION="([^"]+)"', release, re.M)
    if not version or not version[1].startswith("21."):
        raise ValueError("离线检查需要 JBR 21。")
    cache = (Path.home()/".gradle/caches/modules-2/files-2.1").resolve()
    jars = {}
    for group, name, v, digest in PINNED:
        matches = list((cache/group/name/v).glob(f"*/{name}-{v}.jar"))
        if (len(matches)!=1 or matches[0].resolve()!=matches[0] or not matches[0].is_file()
                or matches[0].stat().st_size > 100_000_000 or sha256(matches[0].read_bytes()).hexdigest()!=digest):
            raise ValueError(f"缺少已核验的离线依赖 {name}-{v}。")
        jars[name] = matches[0]
    return java, version[1], jars


def _profile(java, jars, work, output):
    # Test JVM has no access to the compiler JARs, sources, project or user files.
    def q(path):
        return json.dumps(str(path),ensure_ascii=False)
    reads = " ".join(f"(literal {q(p)})" for p in jars)
    writable = f"(allow file-write* (subpath {q(output)}))" if output else ""
    return f"""(version 1)
(deny default)
(import "system.sb")
(deny network*)
(allow signal (target self))
(allow sysctl-read)
(allow file-read-metadata)
(allow process-exec (literal {q(java/'bin/java')}))
(allow file-read* file-map-executable {reads} (subpath {q(java)}) (subpath {q(work)})
    (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom")
    (literal "/private/etc/passwd") (literal "/private/etc/localtime"))
(allow file-write* (literal "/dev/null"))
{writable}
"""


def _execute(work, java, jars, args, *, writable=None, seconds=45):
    profile = _profile(java, jars, work, writable)
    command = ["/usr/bin/sandbox-exec","-p",profile,str(java/"bin/java"),
               "-XX:-UsePerfData","-XX:ActiveProcessorCount=2","-Xmx512m","-XX:MaxMetaspaceSize=256m",
               "-Djava.awt.headless=true","-Dfile.encoding=UTF-8",f"-Duser.home={work}",
               f"-Djava.io.tmpdir={work}","-XX:+DisableAttachMechanism",*args]
    env = dict(HOME=str(work), TMPDIR=str(work), LANG="en_US.UTF-8",JAVA_HOME=str(java),PATH=f"{java}/bin:/usr/bin:/bin")
    deadline = time.monotonic()+seconds
    data = bytearray()
    with subprocess.Popen(command,cwd=work,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,start_new_session=True) as proc:
        try:
            with selectors.DefaultSelector() as poller:
                poller.register(proc.stdout,selectors.EVENT_READ)
                while True:
                    if not poller.select(max(0, deadline-time.monotonic())):
                        raise ValueError("离线 Kotlin 检查超时。")
                    chunk = os.read(proc.stdout.fileno(),65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data)>1_000_000:
                        raise ValueError("离线 Kotlin 检查输出超限。")
            code = proc.wait(timeout=max(0,deadline-time.monotonic()))
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid,signal.SIGKILL)
                proc.wait()
    message = data.decode(errors="replace").replace(str(work),"<scratch>")
    if code and "sandbox-exec:" in message:
        raise ValueError("Kotlin 沙箱未能启动，未执行测试。")
    return code, message


def _classpath(paths):
    return os.pathsep.join(map(str,paths))


def _compile(work, java, jars, files, tests=False, *, module=None, depends=(), friend="main"):
    module = module or ("test" if tests else "main")
    target = work/module
    target.mkdir()
    compiler = [p for k,p in jars.items() if k not in ("junit","hamcrest-core")]
    dependencies = [jars["kotlin-stdlib"], *(work/name for name in depends)]
    if tests:
        dependencies.extend([work/friend,jars["junit"],jars["hamcrest-core"]])
    args = ["-cp", _classpath(compiler), "-Dkotlin.colors.enabled=false", "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
            "-no-reflect","-no-stdlib","-jvm-target","17","-classpath",_classpath(dependencies),
            "-module-name","polyflow_"+module,
            "-d",str(target)]
    if tests:
        args.append(f"-Xfriend-paths={work/friend}")
    with tempfile.TemporaryDirectory(prefix="sources-",dir=work) as temporary:
        source = Path(temporary)
        for path, body in files.items():
            file = source/path
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(body, encoding="utf-8")
        return _execute(work,java,compiler+dependencies,args+[str(source)],writable=target)



# JUnit's default TextListener does not identify passing tests. Keep its events
# separate from user println() calls and check the counts against JUnit's Result.
LISTENER = r"""
import java.io.*;
import java.lang.reflect.Method;
import java.util.*;
import org.junit.Test;
import org.junit.runner.*;
import org.junit.runner.notification.*;
import static java.nio.charset.StandardCharsets.UTF_8;

class PolyflowJUnit extends RunListener {
    private final PrintStream out = System.out;
    private final Set<String> opened = new HashSet<>();
    private final Map<String,Throwable> errors = new HashMap<>();
    private final Set<String> skipped = new HashSet<>();
    static String key(Description d) { return d.getClassName()+"."+d.getMethodName(); }
    static String enc(String value) {
        return Base64.getEncoder().encodeToString(value.getBytes(UTF_8));
    }
    public void testStarted(Description d) { opened.add(key(d)); }
    public void testFailure(Failure f) { errors.put(key(f.getDescription()), f.getException()); }
    public void testAssumptionFailure(Failure f) { skipped.add(key(f.getDescription())); }
    public void testIgnored(Description d) { skipped.add(key(d)); emit(d); }
    public void testFinished(Description d) { opened.remove(key(d)); emit(d); }
    void emit(Description d) {
        Throwable error = errors.get(key(d));
        String state = error!=null ? "failed" : skipped.contains(key(d)) ? "skipped" : "passed";
        String message = error==null ? "" : Objects.toString(error.getMessage(),"");
        out.println(String.join(":", "case", enc(d.getClassName()), enc(d.getMethodName()), state,
                    enc(error==null ? "" : error.getClass().getName()), enc(message.substring(0,Math.min(message.length(),800)))));
    }
    public static void main(String[] args) throws Exception {
        PolyflowJUnit listener = new PolyflowJUnit();
        System.setOut(new PrintStream(OutputStream.nullOutputStream()));
        System.setErr(new PrintStream(OutputStream.nullOutputStream()));
        List<Class<?>> tests = new ArrayList<>();
        int expected = 0;
        for (String name : args) {
            Class<?> c = Class.forName(name,false,PolyflowJUnit.class.getClassLoader());
            int count = 0;
            for (Method m : c.getDeclaredMethods()) if (m.isAnnotationPresent(Test.class)) count++;
            if (count == 0) continue;
            if (c.getEnclosingClass()!=null || c.isAnnotationPresent(RunWith.class)) System.exit(3);
            tests.add(c); expected += count;
        }
        JUnitCore junit = new JUnitCore();
        junit.addListener(listener);
        Result result = junit.run(tests.toArray(new Class<?>[0]));
        if (!listener.opened.isEmpty()) System.exit(3);
        listener.out.printf("end:%d:%d:%d:%d%n", expected, result.getRunCount(), result.getFailureCount(), result.getIgnoreCount());
        listener.out.flush();
        System.exit(result.wasSuccessful()?0:1);
    }
}
"""


def _decode(raw):
    return base64.b64decode(raw,validate=True).decode("utf-8")


def _cases(code, message):
    lines = message.splitlines()
    if code not in (0,1) or not lines or not re.fullmatch(r"end:\d+:\d+:\d+:\d+",lines[-1]):
        raise ValueError("JUnit 退出异常或没有完整回执。")
    expected, executed, failures, ignored = map(int,lines[-1].split(":")[1:])
    cases = []
    for line in lines[:-1]:
        row = line.split(":")
        if len(row)!=6 or row[0]!="case" or row[3] not in ("passed","failed","skipped"):
            raise ValueError("JUnit 用例回执格式不正确。")
        name, method, error, reason = map(_decode,(row[1],row[2],row[4],row[5]))
        if (not name or not method or method=="initializationError" or bool(error)!=(row[3]=="failed")):
            raise ValueError("JUnit 初始化失败或缺少方法级回执。")
        cases.append(dict(name=f"{name}.{method}",class_name=name,method_name=method,
                          status=row[3],failure_type=error,reason=reason))
    if (len(cases)!=expected or len({c["name"] for c in cases})!=expected or executed+ignored!=expected
            or sum(c["status"]=="failed" for c in cases)!=failures or bool(code)!=bool(failures)
            or sum(c["status"]=="skipped" for c in cases)<ignored):
        raise ValueError("JUnit 实际执行清单、退出码和总数不一致。")
    return cases


def _validate(sources, tests):
    for group in (sources,tests):
        if not isinstance(group,dict) or not 1<=len(group)<=24:
            raise ValueError("请分别提供 1–24 份 Kotlin 生产文件和单元测试文件。")
        for path, body in group.items():
            safe_path(path)
            if (not isinstance(path,str) or not re.fullmatch(r"(?:[a-zA-Z0-9_][\w.+-]*/)*[a-zA-Z0-9_][\w.+-]*\.kt",path,re.ASCII)
                    or len(path)>1024 or not isinstance(body,str) or not body.strip() or "\0" in body):
                raise ValueError("离线 Kotlin 只允许受限的相对路径和非空 .kt 源码。")
        if len(canonical(group)) > 220_000:
            raise ValueError("离线 Kotlin 源码超过 220000 字节。")
    if len({p.casefold() for p in [*sources,*tests]})!=len(sources)+len(tests):
        raise ValueError("生产与测试文件有冲突。")


def _suite(work, java, jars):
    for p in (work/"test").rglob("*.class"):
        if (work/"main"/p.relative_to(work/"test")).exists():
            raise ValueError("测试与生产代码存在同名 JVM 类。")
    names = sorted(".".join(p.relative_to(work/"test").with_suffix("").parts)
                   for p in (work/"test").rglob("*.class"))
    return _launch(work, java, jars, [work/"main", work/"test"], names)


def _launch(work, java, jars, roots, names):
    paths = [jars[key] for key in ("kotlin-stdlib","junit","hamcrest-core")]
    if not names or len(names)>500 or any(not re.fullmatch(r"[\w.$]+",n) for n in names):
        raise ValueError("未找到有效的 JUnit 测试类。")
    launcher = work/"PolyflowJUnit.java"
    launcher.write_text(LISTENER)
    args = ["-cp",_classpath(paths+roots),str(launcher),*names]
    return _execute(work,java,paths,args,seconds=20)


def _record_cases(result, code, output):
    cases = _cases(code,output)
    passed,failed,skipped = (sum(c["status"]==state for c in cases)
                             for state in ("passed","failed","skipped"))
    result.update(cases=cases,executed=passed+failed,passed=passed,failed=failed,skipped=skipped)
    if skipped or not cases:
        result.update(reason="JUnit 含跳过或未执行任何测试。")
    else:
        result.update(status="test_failed" if failed else "passed")


def _toolchain(jbr=None):
    tools = dict(kotlin=KOTLIN, junit=JUNIT, jvm_target=17, runner="Kotlin/JVM + JUnitCore",
                 isolation="macOS sandbox-exec", gradle=False)
    if jbr is not None:
        tools.update(jbr=jbr, jars={name:digest for _,name,_,digest in PINNED})
    return tools


def run(sources: dict[str,str], tests: dict[str,str], out: Path):
    """Compile immutable file maps in separate passes. Only real JUnit methods can pass."""
    out = Path(out).absolute()
    if out.resolve()!=out or out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("Kotlin 检查需要独立、空白且无链接的证据目录。")
    out.mkdir(parents=True,exist_ok=True)
    started = time.monotonic()
    result = dict(status="blocked", executed=0, passed=0, failed=0, skipped=0, cases=[],
                  stage="setup",toolchain=_toolchain())
    try:
        _validate(sources,tests)
        result.update(sources_sha256=sha256(canonical(sources)).hexdigest(),tests_sha256=sha256(canonical(tests)).hexdigest())
        java, version, jars = _tools()
        result["toolchain"] = _toolchain(version)
        with tempfile.TemporaryDirectory(prefix="work-",dir=out) as scratch:
            work = Path(scratch)
            for stage,files in (("production",sources),("tests",tests)):
                result["stage"] = stage
                code, output = _compile(work,java,jars,files,stage=="tests")
                save(out/(stage+".json"),dict(exit_code=code,output=output))
                if code:
                    result.update(status="compile_failed" if code==1 else "blocked",
                                  reason=output[:3000] or "Kotlin 编译器异常退出。")
                    break
            else:
                result["stage"]="junit"
                code, output = _suite(work,java,jars)
                save(out/"junit.json",dict(exit_code=code,output=output))
                _record_cases(result, code, output)
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
        result["reason"]=str(exc) if isinstance(exc, ValueError) else "离线工具不可用、运行超时或文件异常。"
    result.update(elapsed_ms=round((time.monotonic()-started)*1000))
    save(out/"result.json",result)
    return result
