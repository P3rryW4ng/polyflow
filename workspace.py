"""Use Git as an immutable snapshot format, including for a plain source folder."""
from contextlib import contextmanager
from pathlib import Path
import os
import tempfile
from common import WorkflowError, base_of, git, materialize

EXCLUDED={"build","dist","node_modules","vendor",".venv","venv","target","__pycache__","private","private-roles","role-docs","secrets","credentials"}
EXTENSIONS={".py",".js",".mjs",".cjs",".ts",".tsx",".java",".kt",".kts",".go",".rs",".toml",".gradle",
            ".xml",".json",".md",".properties",".yaml",".yml",".lock",".cs",".csproj",".sln"}
SPECIAL={"gradlew","Makefile","go.mod","go.sum","Cargo.lock","gradle-wrapper.jar","Gemfile","pom.xml","CMakeLists.txt"}


@contextmanager
def view(folder):
    repo=Path(folder).expanduser().resolve(strict=True)
    if not repo.is_dir(): raise WorkflowError("请选择工作文件夹。")
    if (repo/".git").exists():
        yield repo,base_of(repo),"git"
        return
    # Never create a repository or change the user's plain folder.
    with tempfile.TemporaryDirectory(prefix="workflow-source-") as tmp:
        staged=Path(tmp).resolve()
        size=count=0
        for parent,dirs,names in os.walk(repo,followlinks=False):
            dirs[:]=[d for d in sorted(dirs) if not d.startswith(".") and d.casefold() not in EXCLUDED
                     and not (Path(parent)/d).is_symlink()]
            for name in sorted(names):
                f=Path(parent)/name
                if (name.startswith(".") or f.is_symlink() or not f.is_file() or
                    (f.suffix.lower() not in EXTENSIONS and name not in SPECIAL) or
                    name.casefold() in {"local.properties","key.properties","credentials.json","secrets.json"}): continue
                if f.stat().st_size>8_000_000: raise WorkflowError("普通目录中的单文件超过快照上限。")
                data=f.read_bytes();size+=len(data);count+=1
                if size>64_000_000 or count>3500: raise WorkflowError("普通目录快照超过容量限制。")
                materialize(staged,{f.relative_to(repo).as_posix():(data,os.access(f,os.X_OK))})
        if not count: raise WorkflowError("目录中没有可识别的项目文件。")
        git(staged,"init","-q","--template=");git(staged,"add","-f","--",".")
        # commit-tree via -c author dates would not be deterministic. Use a synthetic
        # commit whose date and identity are supplied on stdin to hash-object.
        tree=git(staged,"write-tree").stdout.decode().strip()
        body=(f"tree {tree}\nauthor Snapshot <snapshot@localhost> 0 +0000\ncommitter Snapshot <snapshot@localhost> 0 +0000\n\nWorkspace snapshot\n").encode()
        commit=git(staged,"hash-object","-t","commit","-w","--stdin",data=body).stdout.decode().strip()
        git(staged,"update-ref","HEAD",commit)
        yield staged,commit,"folder"
