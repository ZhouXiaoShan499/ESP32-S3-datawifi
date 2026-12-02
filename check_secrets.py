#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""提交前机密检查 —— 挡住「本机联调配置被改回源码默认值并误提交」。

为什么需要这个脚本
------------------
本机没有 VPS，真实 WiFi 口令与内网服务器地址只应存在于 `sdkconfig`
（已被 .gitignore 忽略）。但实测中它们会反复被写回
`main/Kconfig.projbuild` 与 `main/main.c` 的默认值（多半是为了直接烧录）。

CI 里虽然有 gitleaks，但那个 job 是 `continue-on-error: true`
（原因：origin 历史里已经有旧凭据，红的是历史），所以**拦不住新提交**。

设计要点：脚本里**不存任何真实凭据**，只校验「源码里的默认值是否仍是
约定的占位符」。这样它既能拦门，本身也不构成新的泄漏点。

用法
----
    python check_secrets.py            # 扫已跟踪文件（CI 用这个）
    python check_secrets.py --staged   # 只扫已暂存内容（提交前手工用）

返回码：0 = 干净，1 = 命中。
"""

import os
import re
import subprocess
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

KCONFIG = "main/Kconfig.projbuild"
MAIN_C = "main/main.c"

# 源码里必须保持的占位值（RFC 5737 文档网段 / 明显的示例串）
PLACEHOLDER = {
    "WIFI_SSID": '"YourWiFiSSID"',
    "WIFI_PASSWORD": '""',
    "SENSOR_SERVER_URL": '"http://192.0.2.10:8000/api/v1/upload"',
}
C_FALLBACK = {
    "CONFIG_WIFI_SSID": '"YourWiFiSSID"',
    "CONFIG_WIFI_PASSWORD": '""',
    "CONFIG_SENSOR_SERVER_URL": '"http://192.0.2.10:8000/api/v1/upload"',
}

# 结构规则：Kconfig 里其它 default 不得出现内网地址
INTERNAL_IP = re.compile(
    r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
# ESP-IDF SoftAP 的固定常量，作为占位值写进 Kconfig 是刻意的（见 Kconfig 注释）
PLACEHOLDER_IPS = {"192.168.4.1", "192.168.4.200"}

SKIP_PREFIX = (".git/", "build/", "managed_components/", "server/data/",
               "server/photos/", "node_modules/")
SKIP_FILES = {"check_secrets.py"}


def _git(*args):
    p = subprocess.run(["git"] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    if p.returncode != 0:
        sys.stderr.write(p.stderr.decode("utf-8", "replace"))
        raise SystemExit(2)
    return [x for x in p.stdout.decode("utf-8", "replace").split("\0") if x]


def target_files(staged):
    if staged:
        return _git("diff", "--cached", "--name-only", "-z")
    return _git("ls-files", "-z")


def looks_binary(path):
    try:
        with open(path, "rb") as f:
            return b"\0" in f.read(4096)
    except OSError:
        return True


def check_kconfig(lines, hits):
    """按 config 块收集 default，只允许约定的占位值。"""
    cur, seen = None, {}
    for no, line in enumerate(lines, 1):
        s = line.strip()
        m = re.match(r"config\s+(\w+)", s)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"default\s+(.+)$", s)
        if not m or not cur or cur in seen:
            continue
        value = m.group(1).strip()
        seen[cur] = value
        if cur in PLACEHOLDER:
            if value != PLACEHOLDER[cur]:
                hits.append((KCONFIG, no,
                             "config %s 的 default 不是占位值（疑似回填真实配置）"
                             % cur, s[:110]))
        else:
            ip = INTERNAL_IP.search(value)
            if ip and ip.group(0) not in PLACEHOLDER_IPS:
                hits.append((KCONFIG, no,
                             "default 里出现内网地址 %s" % ip.group(0), s[:110]))
    # 缺项也算问题：配置项被删掉会让「占位值」检查静默失效
    for name in PLACEHOLDER:
        if name not in seen:
            hits.append((KCONFIG, 0,
                         "缺少 config %s（占位值检查失去靶子）" % name, ""))


def check_main_c(lines, hits):
    for no, line in enumerate(lines, 1):
        m = re.match(r"#define\s+(CONFIG_\w+)\s+(\".*?\")", line.strip())
        if not m or m.group(1) not in C_FALLBACK:
            continue
        name, value = m.group(1), m.group(2)
        if value != C_FALLBACK[name]:
            hits.append((MAIN_C, no,
                         "%s 的兜底值不是占位值（疑似回填真实配置）" % name,
                         line.strip()[:110]))


def main():
    staged = "--staged" in sys.argv[1:]
    scope = "暂存区" if staged else "已跟踪文件"
    hits = []
    scanned = 0

    for path in target_files(staged):
        if path in SKIP_FILES or path.startswith(SKIP_PREFIX):
            continue
        if not os.path.isfile(path) or looks_binary(path):
            continue
        scanned += 1
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except OSError:
            continue
        if path == KCONFIG:
            check_kconfig(lines, hits)
        elif path == MAIN_C:
            check_main_c(lines, hits)

    print("机密检查（%s，共扫 %d 个文本文件）" % (scope, scanned))
    if not hits:
        print("干净：源码默认值仍是占位符，未发现内网地址")
        return 0

    print("\n命中 %d 处 —— 真实值请放 sdkconfig（已 gitignore），源码保持占位："
          % len(hits))
    for path, no, why, snippet in hits:
        loc = "%s:%d" % (path, no) if no else path
        print("  %s  [%s]" % (loc, why))
        if snippet:
            print("      %s" % snippet)
    print("\n占位写法：")
    print('  Kconfig:  WIFI_SSID="YourWiFiSSID" / WIFI_PASSWORD=""')
    print('            SENSOR_SERVER_URL="http://192.0.2.10:8000/api/v1/upload"')
    print('  main.c :  CONFIG_SENSOR_SERVER_URL="http://192.0.2.10:8000/api/v1/upload"')
    return 1


if __name__ == "__main__":
    sys.exit(main())
