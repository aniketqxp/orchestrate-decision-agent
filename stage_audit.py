import base64
import json
import subprocess
import zlib
from pathlib import Path

root = Path(__file__).resolve().parent
out = root / ".kaggle-audit"
out.mkdir(exist_ok=True)
commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
paths = [*root.glob("code/*.py"), root / "audit_run.py"]
files = {p.relative_to(root).as_posix(): base64.b64encode(zlib.compress(p.read_bytes())).decode() for p in paths}
cell = f"""
import base64, os, shutil, subprocess, sys, zlib
from pathlib import Path
repo = Path("/tmp/orchestrate-audit")
subprocess.run(["git","clone","https://github.com/interviewstreet/hackerrank-orchestrate-december26.git",str(repo)],check=True)
subprocess.run(["git","checkout","--detach",{commit!r}],cwd=repo,check=True)
for name, data in {files!r}.items():
    (repo/name).write_bytes(zlib.decompress(base64.b64decode(data)))
if not shutil.which("ffmpeg"):
    subprocess.run(["apt-get","update","-qq"],check=True)
    subprocess.run(["apt-get","install","-y","-qq","ffmpeg"],check=True)
subprocess.run([sys.executable,"audit_run.py"],cwd=repo,check=True)
"""
notebook = dict(nbformat=4, nbformat_minor=5,metadata={"kernelspec":{"display_name":"Python 3",
    "language":"python","name":"python3"}},cells=[dict(id="audit",cell_type="code",metadata={},
    execution_count=None,outputs=[],source=cell.lstrip().splitlines(keepends=True))])
meta = dict(id="aniketqxp/orchestrate-strict-audit",title="Orchestrate Strict Audit",
    code_file="audit.ipynb",language="python",kernel_type="notebook",is_private=True,
    enable_gpu=True,enable_internet=True,dataset_sources=[],competition_sources=[],
    kernel_sources=["aniketqxp/hackerrank-orchestrate-december-26"])
for name, data in (("audit.ipynb",notebook),("kernel-metadata.json",meta)):
    (out/name).write_text(json.dumps(data),encoding="utf8")
