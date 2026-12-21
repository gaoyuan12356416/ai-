#!/usr/bin/env python3
"""Prepare one private launch file for a CPU browser. No browser cookies or X credentials."""
import argparse
import html
import json
import os
from pathlib import Path
import socket
import sys
import urllib.parse


def launch_page(url, username):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme, parsed.netloc, parsed.path) != ("https", "x.com", "/i/oauth2/authorize"):
        raise ValueError("invalid X authorization destination")
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="referrer" content="no-referrer">'
            '<title>X 账号授权</title><p>仅授权 @' + html.escape(username) +
            '。请在 X 官方页面核对账号。</p><a href="' + html.escape(url, quote=True) +
            '" rel="noreferrer">前往 X 官方授权页面</a>'
            '<script>location.replace(document.querySelector("a").href)</script></html>')


def main():
    parser = argparse.ArgumentParser(description="CPU 本机签发一次指定 X 新账号的授权入口")
    parser.add_argument("username")
    parser.add_argument("output", type=Path, help="新的私有启动文件，用完即删")
    args = parser.parse_args()
    handle = args.username.lstrip("@")
    if os.geteuid() != 0:
        parser.error("需要经服务器认证的本机管理员")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(8)
        conn.connect("/var/lib/x-post-automation/x-enrollment.sock")
        conn.sendall(json.dumps({"username": handle}).encode() + b"\n")
        result = json.loads(conn.makefile("rb").readline(8192))
    if "error" in result:
        parser.error(result["error"])
    page = launch_page(result["authorization_url"], handle)
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(page)
    print("X enrollment issued, expires UTC", result["expires_at"])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError):
        sys.exit("Unable to prepare local OAuth launch. Check owner availability and output path.")
