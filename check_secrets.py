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
这里用精确黑名单做真正的硬门禁：零误报，命中即失败。

用法
----
    python check_secrets.py            # 扫已跟踪的全部文件（CI 用这个）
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

# 精确黑名单：出现即视为真实凭据（不是样例、不是占位符）
EXACT = {
    "javi88888888": "真实 WiFi SSID",
    "Aa888888": "真实 WiFi 口令",
    "192.168.100.199": "本机内网服务器地址",
}

# 结构规则：Kconfig 的 default 必须是占位值，不能是任何内网地址
INTERNAL_IP = re.compile(
    r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
KCONFIG = "main/Kconfig.projbuild"

# ESP-IDF SoftAP 的固定常量，作为占位值写进 Kconfig 是刻意的（见 Kconfig 注释），
# 不属于「本机真实配置」，别误报。
PLACEHOLDER_IPS = {"192.168.4.1", "192.168.4.200"}

# 自身必然包含这些字符串，跳过；.git 与构建产物不扫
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
        for no, line in enumerate(lines, 1):
            for needle, why in EXACT.items():
                if needle in line:
                    hits.append((path, no, why, line.strip()[:100]))
            if path == KCONFIG and line.strip().startswith("default"):
                m = INTERNAL_IP.search(line)
                if m and m.group(0) not in PLACEHOLDER_IPS:
                    hits.append((path, no, "Kconfig default 里出现内网地址 %s"
                                 % m.group(0), line.strip()[:100]))

    print("机密检查（%s，共扫 %d 个文本文件）" % (scope, scanned))
    if not hits:
        print("干净：未发现真实 WiFi 凭据或内网地址")
        return 0

    print("\n命中 %d 处 —— 真实值请放 sdkconfig（已 gitignore），源码保持占位：" % len(hits))
    for path, no, why, snippet in hits:
        print("  %s:%d  [%s]\n      %s" % (path, no, why, snippet))
    print("\n占位写法参考：")
    print('  Kconfig:  default "YourWiFiSSID" / default "" / default "http://192.0.2.10:8000/api/v1/upload"')
    print('  main.c :  #define CONFIG_SENSOR_SERVER_URL "http://192.0.2.10:8000/api/v1/upload"')
    return 1


if __name__ == "__main__":
    sys.exit(main())
