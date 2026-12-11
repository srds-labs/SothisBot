"""按生产模块选测，保留文件级进程隔离；不改变 pytest 用例或断言。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests/suites.json"


def select(manifest, groups, targets):
    known = {name for files in manifest["groups"].values() for name in files}
    excluded = set(manifest["excluded"])
    actual = {p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("test_*.py")}
    if actual != known | excluded or known & excluded:
        raise ValueError("测试清单未同步；请检查新增/删除文件及生产归属: "
                         + str(sorted(actual ^ (known | excluded))))
    selected = []
    for group in groups:
        if group == "production":
            selected.extend(sorted(known))
        elif group in manifest["groups"]:
            selected.extend(manifest["groups"][group])
        else:
            raise ValueError(f"未知分组: {group}")
    for target in targets:
        target = target.replace("\\", "/")
        if target.split("::")[0] not in known:
            raise ValueError(f"不属于生产测试清单: {target}")
        selected.append(target)
    # 已选完整文件时无需再执行其单个节点。
    files = {s for s in selected if "::" not in s}
    return sorted({s for s in selected if "::" not in s or s.split("::")[0] not in files})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", nargs="*", help="测试文件或 pytest node ID")
    parser.add_argument("--group", action="append", default=[], help="可重复；production 为生产完整回归")
    parser.add_argument("--list", action="store_true", help="仅列出范围，不导入测试")
    parser.add_argument("-k", default=None, help="pytest 用例名称筛选")
    parser.add_argument("--verbose", action="store_true", help="显示完整 pytest 输出")
    parser.add_argument("--durations", type=int, default=0, help="记录慢测试数量")
    parser.add_argument("--coverage", action="store_true", help="采集行/分支及子进程覆盖率，默认关闭")
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    try:
        selected = select(manifest, args.group, args.targets)
        if not selected:
            raise ValueError("请指定测试文件或 --group；不默认执行全量。分组: "
                             + ", ".join(manifest["groups"]) + ", production")
    except ValueError as exc:
        parser.error(str(exc))
    if args.list:
        print("\n".join(selected))
        return 0
    # NoneBot 的 Env() 也可能自动探测 cwd/.env，单设 SOTHIS_ENV_FILE 不够。
    if any(p.name != ".env.example" for p in ROOT.glob(".env*")):
        parser.error("请在不含真实 .env* 的临时源码副本运行；不要移动或读取生产配置")
    report = ROOT / ".cache/test-runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    report.mkdir(parents=True)
    results = []
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="sothis-tests-") as temporary:
        home = Path(temporary)
        config = home / "empty.env"
        config.touch()
        # 仅继承进程启动所需变量，不继承业务凭据、pytest 参数或生产路径。
        allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                   "LANG", "LC_ALL", "LD_LIBRARY_PATH"}
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / "config"),
                   XDG_DATA_HOME=str(home / "data"), XDG_CACHE_HOME=str(home / "cache"),
                   APPDATA=str(home / "appdata"), LOCALAPPDATA=str(home / "localappdata"),
                   SOTHIS_ENV_FILE=str(config), PYTHONUTF8="1", MPLBACKEND="Agg")
        if args.coverage:
            env.update(COVERAGE_RCFILE=str(ROOT / ".coveragerc"), COVERAGE_FILE=str(report / ".coverage"))
        for index, target in enumerate(selected, 1):
            command = [sys.executable, "-m", "pytest", "-q", "--tb=short", "-ra", target]
            if args.coverage:
                command[1:1] = ["-m", "coverage", "run"]
            if args.k:
                command.extend(["-k", args.k])
            if args.durations:
                command.append(f"--durations={args.durations}")
            before = time.perf_counter()
            run = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
            elapsed = time.perf_counter() - before
            log = report / f"{index:03d}.log"
            log.write_text(run.stdout, encoding="utf-8")
            summaries = [line for line in run.stdout.splitlines()
                         if re.search(r"\b(?:passed|failed|skipped|error|errors|deselected)\b.*\bin \d", line)]
            summary = summaries[-1] if summaries else f"pytest exit={run.returncode}"
            print(f"[{index}/{len(selected)}] {target}: {summary} ({elapsed:.2f}s)", flush=True)
            if args.verbose or run.returncode:
                print(run.stdout, end="", flush=True)
            elif "skipped" in summary:
                print("\n".join(line for line in run.stdout.splitlines() if line.startswith("SKIPPED")), flush=True)
            results.append(dict(target=target, exit_code=run.returncode, seconds=elapsed,
                                bytes=len(run.stdout.encode("utf-8")), lines=len(run.stdout.splitlines()),
                                summary=summary, log=log.name))
        coverage_ok = True
        if args.coverage:
            for arguments in (["combine", "--keep", str(report)], ["json", "-o", str(report / "coverage.json")]):
                measured = subprocess.run([sys.executable, "-m", "coverage", *arguments], cwd=ROOT, env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          encoding="utf-8", errors="replace")
                with (report / "coverage.log").open("a", encoding="utf-8") as output:
                    output.write(measured.stdout)
                if measured.returncode:
                    coverage_ok = False
                    print(measured.stdout, end="")
                    break
            if coverage_ok:
                totals = json.loads((report / "coverage.json").read_text(encoding="utf-8"))["totals"]
                print(f"覆盖率（行+分支）: {totals['percent_covered']:.2f}%；报告: {report / 'coverage.json'}")
    total = time.perf_counter() - start
    failed = sum(item["exit_code"] != 0 for item in results)
    (report / "summary.json").write_text(json.dumps(dict(seconds=total, results=results,
                                                   overhead_seconds=total-sum(r['seconds'] for r in results),
                                                   coverage=args.coverage, coverage_ok=coverage_ok),
                                                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"文件/节点 {len(results)}，失败进程 {failed}，耗时 {total:.2f}s；日志: {report}")
    return 1 if failed or not coverage_ok else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
