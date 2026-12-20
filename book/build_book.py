#!/usr/bin/env python3
"""Build, validate and print the CloudOps technical book.

Usage:
    python book/build_book.py --check
    python book/build_book.py --html
    python book/build_book.py --pdf
    python book/build_book.py --all
"""
from __future__ import annotations

import argparse
import base64
import html as html_lib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent
CHAPTERS = ROOT / "chapters"
FIGURES = ROOT / "figures"
DIST = ROOT / "dist"
BOOK_TITLE = "云原生私有云平台工程实践"
BOOK_SUBTITLE = "OpenStack、Kubernetes、Prometheus 与 CloudOps"
BOOK_AUTHOR = "MM-2 CloudOps 项目组"
BOOK_VERSION = "2026 年 12 月 · 黑白印刷版"

PARTS = [
    ("第一篇", "基础与环境", 1, 5, "从项目背景、实验环境、Linux 系统预配、虚拟化原理到自动化部署工程，建立一体化私有云的底座认知。"),
    ("第二篇", "OpenStack 基础设施层", 6, 15, "围绕 Keystone、Glance、Nova、Placement、Neutron、OVS、Horizon 与运维安全，剖析 IaaS 控制面与数据面。"),
    ("第三篇", "Kubernetes 容器平台", 16, 25, "从容器运行时、kubeadm、工作负载、服务发现、网络存储到事件持久化、多集群与安全实践。"),
    ("第四篇", "可观测性体系", 26, 31, "讲解 Prometheus、Exporter、PromQL、Alertmanager、Grafana 以及日志与采样构成的统一可观测性。"),
    ("第五篇", "CloudOps 后端架构", 32, 40, "深入 Python 标准库服务、认证 RBAC、双后端存储、客户端封装、主机 Agent、服务订阅、应用商店与流水线引擎。"),
    ("第六篇", "CloudOps 前端与交互", 41, 45, "覆盖 Vue 3 + Vite 工程、路由与通用组件、数据可视化、主题国际化与 28 个业务页面的体验设计。"),
    ("第七篇", "平台治理与运维", 46, 49, "讨论多租户与配额、通知日志审计、配置中心与可移植部署，以及容量、可靠性与安全治理。"),
    ("第八篇", "综合实践与展望", 50, 50, "通过端到端实战、故障案例库、知识图谱与演进路线，把全书知识串成完整闭环。"),
]

MD = MarkdownIt("commonmark", {"html": True, "linkify": False, "typographer": False})
MD.enable("table")
MD.enable("strikethrough")


def cn_count(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def chapter_files():
    return sorted(CHAPTERS.glob("*.md"))


def chapter_number(path: Path) -> int:
    m = re.match(r"(\d+)-", path.name)
    if not m:
        raise ValueError(f"invalid chapter filename: {path.name}")
    return int(m.group(1))


def chapter_title(text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+?)\s*$", text, re.M)
    return m.group(1).strip() if m else fallback


def strip_tags(fragment: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def collect_stats():
    files = chapter_files()
    rows = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        rows.append({
            "file": f.name,
            "number": chapter_number(f),
            "title": chapter_title(text, f.stem),
            "cn": cn_count(text),
            "chars": len(text),
        })
    return rows


def check_book():
    files = chapter_files()
    errors = []
    if len(files) != 50:
        errors.append(f"章节数量应为 50，实际为 {len(files)}")
    for idx, f in enumerate(files, 1):
        if chapter_number(f) != idx:
            errors.append(f"章节编号不连续：期望 {idx}，实际 {f.name}")
        text = f.read_text(encoding="utf-8")
        n = cn_count(text)
        if n < 9500:
            errors.append(f"{f.name} 汉字数不足：{n} < 9500")
        for m in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", text):
            target = (f.parent / m.group(1)).resolve()
            if not target.exists():
                errors.append(f"{f.name} 图片不存在：{m.group(1)}")
        for kw in ("TODO", "待补充", "lorem ipsum"):
            if kw in text:
                errors.append(f"{f.name} 含占位标记：{kw}")
    for p in list(ROOT.glob("*.md")) + list(FIGURES.glob("*.svg")):
        if not p.exists():
            errors.append(f"缺少文件：{p}")
    total_cn = sum(r["cn"] for r in collect_stats())
    total_chars = sum(r["chars"] for r in collect_stats())
    print(f"chapters={len(files)} total_cn={total_cn} total_chars={total_chars} figures={len(list(FIGURES.glob('*.svg')))}")
    if errors:
        print("CHECK FAILED:")
        for e in errors:
            print(" -", e)
        raise SystemExit(1)
    if total_cn < 500000:
        print(f"CHECK FAILED: 总汉字数 {total_cn} < 500000")
        raise SystemExit(1)
    print("CHECK OK")
    return collect_stats()


def extract_headings(rendered_html: str):
    headings = []
    for m in re.finditer(r"<h([1-3])>(.*?)</h\1>", rendered_html, re.S):
        headings.append((int(m.group(1)), strip_tags(m.group(2))))
    return headings


def render_chapter(f: Path, number: int, used_ids: set):
    text = f.read_text(encoding="utf-8")
    raw = MD.render(text)
    h2_list = []
    counter = {"h2": 0, "h3": 0}

    def repl_h(m):
        tag = m.group(1)
        inner = m.group(2)
        if tag == "1":
            hid = f"ch-{number}"
            return f'<h1 id="{hid}">{inner}</h1>'
        if tag == "2":
            counter["h2"] += 1
            hid = f"ch-{number}-{counter['h2']}"
            title = strip_tags(inner)
            if title not in ("本章导读", "本章小结", "思考与实践"):
                h2_list.append((hid, title))
            return f'<h2 id="{hid}">{inner}</h2>'
        counter["h3"] += 1
        hid = f"ch-{number}-{counter['h2']}-{counter['h3']}"
        return f'<h3 id="{hid}">{inner}</h3>'

    body = re.sub(r"<h([1-3])>(.*?)</h\1>", repl_h, raw, flags=re.S)
    for hid, _ in h2_list:
        if hid in used_ids:
            raise RuntimeError(f"duplicate id {hid}")
        used_ids.add(hid)
    return body, h2_list


def part_for(n: int):
    for part in PARTS:
        if part[2] <= n <= part[3]:
            return part
    raise ValueError(n)


def generate_toc_md(rows):
    lines = ["# 目录", "", f"> 《{BOOK_TITLE}——{BOOK_SUBTITLE}》", ""]
    for part in PARTS:
        lines += [f"## {part[0]} {part[1]}（第 {part[2]}–{part[3]} 章）", ""]
        for r in rows:
            if part[2] <= r["number"] <= part[3]:
                lines.append(f"- [{r['title']}](chapters/{r['file']})")
                text = (CHAPTERS / r["file"]).read_text(encoding="utf-8")
                h2s = []
                in_code = False
                for line in text.splitlines():
                    if line.strip().startswith("```"):
                        in_code = not in_code
                        continue
                    if not in_code:
                        m = re.match(r"^##\s+(.+?)\s*$", line)
                        if m and m.group(1).strip() not in ("本章导读", "本章小结", "思考与实践"):
                            h2s.append(m.group(1).strip())
                for h2 in h2s:
                    lines.append(f"  - {h2}")
        lines.append("")
    lines += ["## 附录", "", "- [附录 A 术语表](99-附录A-术语表.md)", "- [附录 B 参考文献与延伸阅读](99-附录B-参考文献.md)", ""]
    (ROOT / "目录.md").write_text("\n".join(lines), encoding="utf-8")
    return lines


CSS = r"""
:root { color-scheme: only light; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: #fff; color: #111; }
@page { size: A4; }
body {
  font-family: "SimSun", "Songti SC", "Noto Serif CJK SC", "Source Han Serif SC", serif;
  font-size: 9.6pt;
  line-height: 1.68;
  text-align: justify;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3, h4, .sans { font-family: "Microsoft YaHei", "SimHei", "Noto Sans CJK SC", sans-serif; }
h1 {
  font-size: 20pt; line-height: 1.35; margin: 0 0 10pt; padding-bottom: 6pt;
  border-bottom: 2.2pt solid #111; letter-spacing: 0.02em;
}
h2 {
  font-size: 13.2pt; line-height: 1.4; margin: 16pt 0 6pt; padding-left: 6pt;
  border-left: 4pt solid #111; break-after: avoid;
}
h3 { font-size: 10.8pt; margin: 11pt 0 4pt; break-after: avoid; }
p { margin: 0 0 5.5pt; orphans: 3; widows: 3; }
strong { font-weight: 700; }
em { font-style: italic; }
a { color: #111; text-decoration: underline; text-decoration-thickness: 0.5pt; }
blockquote {
  margin: 8pt 0 10pt; padding: 6pt 10pt; border-left: 3pt solid #333;
  background: #f5f5f5; font-size: 9.2pt;
}
blockquote p { margin: 0; }
ul, ol { margin: 3pt 0 7pt 0; padding-left: 20pt; }
li { margin: 1.5pt 0; }
code {
  font-family: "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace;
  font-size: 8.6pt; background: #f0f0f0; padding: 0.3pt 2.2pt; border-radius: 1.5pt;
}
pre {
  font-family: "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace;
  font-size: 7.35pt; line-height: 1.45; background: #f6f6f6;
  border: 0.5pt solid #888; border-radius: 2pt; padding: 5pt 7pt;
  margin: 5pt 0 8pt; white-space: pre-wrap; word-break: break-word;
  text-align: left; orphans: 3; widows: 3;
}
pre code { background: transparent; padding: 0; font-size: inherit; }
table {
  width: 100%; border-collapse: collapse; margin: 6pt 0 9pt;
  font-size: 7.9pt; line-height: 1.42; font-family: "Microsoft YaHei", "SimSun", sans-serif;
  text-align: left;
}
thead { display: table-header-group; }
th, td { border: 0.5pt solid #555; padding: 3pt 4pt; vertical-align: top; }
th { background: #e9e9e9; font-weight: 700; }
tbody tr { break-inside: avoid; }
img { display: block; max-width: 100%; max-height: 205mm; width: auto; height: auto; margin: 8pt auto 3pt; }
p:has(> img) { break-inside: avoid; break-after: avoid; text-align: center; margin: 8pt 0 2pt; }
p:has(> img) + p { text-align: center; font-family: "Microsoft YaHei", sans-serif; font-size: 8.3pt; color: #222; margin: 0 0 9pt; }
.page-break { break-before: page; }
.frontmatter { break-after: page; }
.frontmatter h1 { margin-top: 0; }
.toc { break-after: page; }
.toc h1 { margin-top: 0; }
.toc-part { break-inside: avoid; margin: 8pt 0 5pt; padding-top: 3pt; border-top: 1pt solid #111; }
.toc-part-title { font-family: "Microsoft YaHei", sans-serif; font-weight: 700; font-size: 10pt; margin: 0 0 3pt; }
.toc ol { list-style: none; padding-left: 0; margin: 0; }
.toc-chapter { margin: 2.5pt 0 1pt; font-family: "Microsoft YaHei", sans-serif; font-size: 8.8pt; font-weight: 700; }
.toc-sections { columns: 2; column-gap: 16pt; font-size: 7.8pt; line-height: 1.4; color: #222; margin: 0 0 3pt 10pt; }
.toc-sections div { break-inside: avoid; }
.toc a { text-decoration: none; }
.part-divider {
  break-before: page; break-after: page; height: 238mm; display: flex; flex-direction: column;
  justify-content: center; padding: 0 14mm; page-break-inside: avoid;
}
.part-label { font-family: "Microsoft YaHei", sans-serif; font-size: 15pt; letter-spacing: 0.18em; font-weight: 700; margin-bottom: 9pt; }
.part-title { font-family: "Microsoft YaHei", "SimHei", sans-serif; font-size: 29pt; line-height: 1.3; font-weight: 700; margin-bottom: 13pt; }
.part-rule { height: 2.5pt; background: #111; width: 58mm; margin-bottom: 12pt; }
.part-desc { font-size: 11pt; line-height: 1.8; max-width: 128mm; color: #222; }
.part-chapters { margin-top: 20pt; font-family: "Microsoft YaHei", sans-serif; font-size: 9.3pt; line-height: 1.8; color: #333; }
.chapter { break-before: page; }
.chapter > h1:first-child { margin-top: 0; }
.appendix { break-before: page; }
"""

COVER_CSS = r"""
@page { size: A4; margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: #fff; color: #111; width: 210mm; height: 297mm; overflow: hidden; }
.cover {
  width: 210mm; height: 297mm; padding: 25mm 22mm 20mm; position: relative;
  font-family: "Microsoft YaHei", "SimHei", sans-serif; page-break-after: avoid;
}
.cover-top { font-size: 10pt; letter-spacing: 0.28em; font-weight: 700; }
.cover-rule { height: 2.6pt; background: #111; margin: 7mm 0 20mm; }
.cover-kicker { font-size: 10pt; letter-spacing: 0.12em; color: #333; margin-bottom: 8mm; }
.cover h1 { font-size: 37pt; line-height: 1.32; margin: 0 0 8mm; font-weight: 800; letter-spacing: 0.02em; font-family: "Microsoft YaHei", "SimHei", sans-serif; border: none; padding: 0; }
.cover-sub { font-size: 15pt; line-height: 1.6; font-weight: 700; margin-bottom: 12mm; }
.cover-art { margin: 5mm 0 13mm; }
.cover-meta { display: flex; gap: 8mm; font-size: 10pt; border-top: 1pt solid #111; border-bottom: 1pt solid #111; padding: 5mm 0; margin-bottom: 13mm; letter-spacing: 0.08em; }
.cover-desc { font-size: 10pt; line-height: 1.9; max-width: 150mm; color: #222; margin-bottom: 14mm; }
.cover-foot { position: absolute; left: 22mm; right: 22mm; bottom: 20mm; border-top: 1pt solid #111; padding-top: 5mm; display: flex; justify-content: space-between; align-items: flex-end; font-size: 10pt; }
.cover-foot strong { display: block; font-size: 12pt; margin-bottom: 2mm; }
.cover-edition { text-align: right; font-size: 9pt; line-height: 1.7; }
"""

COVER_ART = r"""
<svg xmlns="http://www.w3.org/2000/svg" width="640" height="200" viewBox="0 0 640 200">
  <rect x="2" y="2" width="636" height="196" fill="#fff" stroke="#111" stroke-width="2"/>
  <rect x="26" y="128" width="130" height="46" fill="#fff" stroke="#111" stroke-width="2"/>
  <text x="91" y="156" text-anchor="middle" font-family="Microsoft YaHei, SimHei, sans-serif" font-size="14" font-weight="700" fill="#111">OpenStack</text>
  <rect x="184" y="128" width="130" height="46" fill="#fff" stroke="#111" stroke-width="2"/>
  <text x="249" y="156" text-anchor="middle" font-family="Microsoft YaHei, SimHei, sans-serif" font-size="14" font-weight="700" fill="#111">Kubernetes</text>
  <rect x="342" y="128" width="130" height="46" fill="#fff" stroke="#111" stroke-width="2"/>
  <text x="407" y="156" text-anchor="middle" font-family="Microsoft YaHei, SimHei, sans-serif" font-size="14" font-weight="700" fill="#111">Prometheus</text>
  <rect x="500" y="128" width="114" height="46" fill="#111" stroke="#111" stroke-width="2"/>
  <text x="557" y="156" text-anchor="middle" font-family="Microsoft YaHei, SimHei, sans-serif" font-size="14" font-weight="700" fill="#fff">CloudOps</text>
  <line x1="91" y1="128" x2="249" y2="96" stroke="#111" stroke-width="2"/>
  <line x1="249" y1="96" x2="407" y2="128" stroke="#111" stroke-width="2"/>
  <line x1="407" y1="128" x2="557" y2="96" stroke="#111" stroke-width="2"/>
  <rect x="160" y="46" width="320" height="50" fill="#fff" stroke="#111" stroke-width="2"/>
  <text x="320" y="78" text-anchor="middle" font-family="Microsoft YaHei, SimHei, sans-serif" font-size="16" font-weight="700" fill="#111">一体化私有云 · 统一管理面</text>
  <line x1="320" y1="96" x2="320" y2="128" stroke="#111" stroke-width="2"/>
  <circle cx="91" cy="96" r="4" fill="#111"/><circle cx="557" cy="96" r="4" fill="#111"/>
  <line x1="32" y1="26" x2="608" y2="26" stroke="#111" stroke-width="1"/>
</svg>
"""

COVER_HTML = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{BOOK_TITLE}</title><style>{COVER_CSS}</style></head>
<body>
<div class="cover">
  <div class="cover-top">MM-2 CLOUDOPS · 技术专著</div>
  <div class="cover-rule"></div>
  <div class="cover-kicker">PRIVATE CLOUD · CLOUD NATIVE · OBSERVABILITY</div>
  <h1>云原生私有云平台<br>工程实践</h1>
  <div class="cover-sub">OpenStack、Kubernetes、<br>Prometheus 与 CloudOps</div>
  <div class="cover-art">{COVER_ART}</div>
  <div class="cover-meta"><span>原理剖析</span><span>架构设计</span><span>部署实践</span><span>运维排障</span><span>综合实战</span></div>
  <div class="cover-desc">以真实运行的一体化私有云实验平台为案例，系统讲解 IaaS、容器编排、可观测性与云管理平台的关键机制与工程方法。8 篇 50 章，图文并茂，适合黑白印刷。</div>
  <div class="cover-foot">
    <div><strong>{BOOK_AUTHOR}</strong>编著</div>
    <div class="cover-edition">{BOOK_VERSION}<br>约 51 万中文字 · 12 幅黑白矢量插图</div>
  </div>
</div>
</body></html>
"""


def header_footer_templates():
    header = (
        '<div style="width:100%;font-size:7px;color:#333;padding:0 18mm;'
        'font-family:Microsoft YaHei,SimSun,sans-serif;display:flex;justify-content:space-between;'
        '-webkit-print-color-adjust:exact;">'
        f'<span>{BOOK_TITLE}</span><span>{BOOK_SUBTITLE}</span></div>'
    )
    footer = (
        '<div style="width:100%;font-size:7.5px;color:#222;padding:0 18mm;text-align:center;'
        'font-family:Microsoft YaHei,SimSun,sans-serif;-webkit-print-color-adjust:exact;">'
        '第 <span class="pageNumber"></span> 页 / 共 <span class="totalPages"></span> 页'
        '&nbsp;&nbsp;·&nbsp;&nbsp;' + BOOK_AUTHOR + '</div>'
    )
    return header, footer


def build_html(stats):
    DIST.mkdir(parents=True, exist_ok=True)
    used_ids = set()

    # Cover
    (DIST / "cover.html").write_text(COVER_HTML, encoding="utf-8")

    # Front matter
    front_src = ROOT / "00-前言与阅读指南.md"
    front_html = MD.render(front_src.read_text(encoding="utf-8"))
    # assign anchors for front matter headings
    front_html = re.sub(r"<h1>", '<h1 id="front-matter">', front_html, count=1)

    # TOC
    toc_parts = ['<section class="toc"><h1 id="toc">目录</h1>']
    for part in PARTS:
        toc_parts.append('<div class="toc-part">')
        toc_parts.append(f'<div class="toc-part-title">{html_lib.escape(part[0])} {html_lib.escape(part[1])}（第 {part[2]}–{part[3]} 章）</div>')
        toc_parts.append('<ol>')
        for r in stats:
            if not (part[2] <= r["number"] <= part[3]):
                continue
            f = CHAPTERS / r["file"]
            body, h2_list = render_chapter(f, r["number"], used_ids)
            r["_body"] = body
            r["_h2"] = h2_list
            toc_parts.append(
                f'<li><div class="toc-chapter"><a href="#ch-{r["number"]}">{html_lib.escape(r["title"])}</a></div>'
            )
            if h2_list:
                toc_parts.append('<div class="toc-sections">')
                for hid, title in h2_list:
                    toc_parts.append(f'<div><a href="#{hid}">{html_lib.escape(title)}</a></div>')
                toc_parts.append('</div>')
            toc_parts.append('</li>')
        toc_parts.append('</ol></div>')
    toc_parts.append('<div class="toc-part"><div class="toc-part-title">附录</div><ol>'
                     '<li><div class="toc-chapter"><a href="#appendix-a">附录 A 术语表</a></div></li>'
                     '<li><div class="toc-chapter"><a href="#appendix-b">附录 B 参考文献与延伸阅读</a></div></li>'
                     '</ol></div></section>')
    toc_html = "\n".join(toc_parts)

    # Chapters and part dividers
    chapter_html = []
    current_part = None
    for r in stats:
        part = part_for(r["number"])
        if current_part != part[0]:
            current_part = part[0]
            ch_titles = [x["title"] for x in stats if part[2] <= x["number"] <= part[3]]
            chapter_html.append(
                f'<section class="part-divider" id="part-{html_lib.escape(part[0])}">'
                f'<div class="part-label">{html_lib.escape(part[0])}</div>'
                f'<div class="part-title">{html_lib.escape(part[1])}</div>'
                f'<div class="part-rule"></div>'
                f'<div class="part-desc">{html_lib.escape(part[4])}</div>'
                f'<div class="part-chapters">' + "<br>".join(html_lib.escape(t) for t in ch_titles) + '</div>'
                f'</section>'
            )
        chapter_html.append(f'<section class="chapter" data-chapter="{r["number"]}">{r["_body"]}</section>')

    # Appendices
    app_a = MD.render((ROOT / "99-附录A-术语表.md").read_text(encoding="utf-8"))
    app_a = re.sub(r"<h1>", '<h1 id="appendix-a">', app_a, count=1)
    app_b = MD.render((ROOT / "99-附录B-参考文献.md").read_text(encoding="utf-8"))
    app_b = re.sub(r"<h1>", '<h1 id="appendix-b">', app_b, count=1)
    appendices = f'<section class="appendix">{app_a}</section><section class="appendix">{app_b}</section>'

    body = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<title>{html_lib.escape(BOOK_TITLE)}——{html_lib.escape(BOOK_SUBTITLE)}</title>'
        f'<meta name="author" content="{html_lib.escape(BOOK_AUTHOR)}">'
        f'<meta name="description" content="OpenStack、Kubernetes、Prometheus 与 CloudOps 专业技术专著">'
        f'<style>{CSS}</style></head><body>'
        f'<section class="frontmatter">{front_html}</section>'
        f'{toc_html}'
        + "\n".join(chapter_html)
        + appendices
        + '</body></html>'
    )
    out = DIST / "body.html"
    out.write_text(body, encoding="utf-8")
    print(f"HTML written: {out} ({out.stat().st_size:,} bytes)")
    return DIST / "cover.html", out


def find_chrome():
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    raise RuntimeError("Chrome/Edge not found; set CHROME_PATH")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class CDP:
    def __init__(self, ws_url, timeout=900):
        import websocket  # type: ignore
        self.ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        self.seq = 0

    def call(self, method, params=None):
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.seq:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def print_pdf_via_chrome(chrome, cover_html, body_html):
    DIST.mkdir(parents=True, exist_ok=True)
    port = free_port()
    profile = tempfile.mkdtemp(prefix="cloudops-book-chrome-")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    args = [
        chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--disable-extensions", "--allow-file-access-from-files", "--remote-allow-origins=*",
        f"--remote-debugging-port={port}", f"--user-data-dir={profile}", "--window-size=1400,1000",
        "about:blank",
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
    try:
        version = None
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as resp:
                    version = json.loads(resp.read().decode("utf-8"))
                    break
            except Exception:
                time.sleep(0.25)
        if not version:
            raise RuntimeError("Chrome remote debugging did not start")
        # get a page target
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        page = next((t for t in targets if t.get("type") == "page"), None)
        if not page or not page.get("webSocketDebuggerUrl"):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
            with urllib.request.urlopen(req, timeout=5) as resp:
                page = json.loads(resp.read().decode("utf-8"))
        cdp = CDP(page["webSocketDebuggerUrl"], timeout=900)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 255, "g": 255, "b": 255, "a": 1}})

        def load_and_wait(path: Path):
            cdp.call("Page.navigate", {"url": path.resolve().as_uri()})
            deadline = time.time() + 120
            while time.time() < deadline:
                res = cdp.call("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True})
                if res.get("result", {}).get("value") == "complete":
                    break
                time.sleep(0.25)
            time.sleep(1.0)
            cdp.call("Runtime.evaluate", {"expression": "document.fonts && document.fonts.ready", "awaitPromise": True, "returnByValue": True})

        header, footer = header_footer_templates()
        base_print = {
            "printBackground": True,
            "preferCSSPageSize": True,
            "paperWidth": 8.27,
            "paperHeight": 11.69,
            "scale": 1,
            "transferMode": "ReturnAsBase64",
        }
        # Cover: no header/footer, zero margins, fills A4
        load_and_wait(cover_html)
        cover_data = cdp.call("Page.printToPDF", {
            "printBackground": True, "preferCSSPageSize": True, "displayHeaderFooter": False,
            "paperWidth": 8.27, "paperHeight": 11.69, "marginTop": 0, "marginBottom": 0,
            "marginLeft": 0, "marginRight": 0, "scale": 1, "transferMode": "ReturnAsBase64",
        })
        cover_pdf = DIST / "cover.pdf"
        cover_pdf.write_bytes(base64.b64decode(cover_data["data"]))
        print(f"cover pdf: {cover_pdf.stat().st_size:,} bytes")

        # Body: header/footer and print margins
        load_and_wait(body_html)
        body_data = cdp.call("Page.printToPDF", {
            **base_print,
            "displayHeaderFooter": True,
            "headerTemplate": header,
            "footerTemplate": footer,
            "marginTop": 0.72, "marginBottom": 0.78, "marginLeft": 0.68, "marginRight": 0.68,
            "timeout": 600000,
        })
        body_pdf = DIST / "body.pdf"
        body_pdf.write_bytes(base64.b64decode(body_data["data"]))
        print(f"body pdf: {body_pdf.stat().st_size:,} bytes")
        cdp.close()
        return cover_pdf, body_pdf
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        for _ in range(20):
            try:
                shutil.rmtree(profile)
                break
            except Exception:
                time.sleep(0.25)


def merge_pdf_and_bookmarks(cover_pdf, body_pdf, stats):
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    doc = pymupdf.open(str(cover_pdf))
    body = pymupdf.open(str(body_pdf))
    doc.insert_pdf(body)
    body.close()
    doc.set_metadata({
        "title": f"{BOOK_TITLE}——{BOOK_SUBTITLE}",
        "author": BOOK_AUTHOR,
        "subject": "OpenStack、Kubernetes、Prometheus 与 CloudOps 专业技术专著（黑白印刷版）",
        "keywords": "OpenStack, Kubernetes, Prometheus, Grafana, CloudOps, 私有云, 云原生, 运维",
        "creator": "book/build_book.py",
        "producer": "Chrome Headless + PyMuPDF",
    })

    def norm(s: str) -> str:
        return re.sub(r"\s+", "", s)

    page_texts = [norm(page.get_text("text")) for page in doc]
    toc = []

    def find_page(needle, extra="", start=0):
        n = norm(needle)
        e = norm(extra) if extra else ""
        for i in range(start, len(page_texts)):
            t = page_texts[i]
            if n in t and (not e or e in t):
                return i + 1
        return None

    toc.append([1, "封面", 1])
    fm_page = find_page("前言与阅读指南", "为什么写这本书")
    if fm_page:
        toc.append([1, "前言与阅读指南", fm_page])
    toc_page = find_page("目录", "第一篇基础与环境", start=2)
    if not toc_page:
        toc_page = find_page("目录", start=2)
    if toc_page:
        toc.append([1, "目录", toc_page])

    chapter_pages = {}
    for r in stats:
        p = find_page(r["title"], "本章导读", start=max((toc_page or 1) + 1, 2))
        if not p:
            p = find_page(r["title"], start=max((toc_page or 1) + 1, 2))
        if p:
            chapter_pages[r["number"]] = p

    current_part = None
    for r in stats:
        part = part_for(r["number"])
        if current_part != part[0]:
            current_part = part[0]
            ch_page = chapter_pages.get(r["number"])
            part_page = None
            if ch_page and ch_page > 2:
                prev = ch_page - 1
                if part[0][:3] in page_texts[prev - 1] and part[1][:6] in page_texts[prev - 1]:
                    part_page = prev
            if not part_page:
                part_page = find_page(part[0] + part[1], start=max((toc_page or 1) + 1, 2))
            if part_page:
                toc.append([1, f"{part[0]} {part[1]}", part_page])
        if r["number"] in chapter_pages:
            toc.append([2, r["title"], chapter_pages[r["number"]]])
    search_from = chapter_pages.get(50, toc_page or 1) - 1
    for label, needle in (("附录 A 术语表", "附录A术语表"), ("附录 B 参考文献与延伸阅读", "附录B参考文献与延伸阅读")):
        p = find_page(needle, start=search_from)
        if p:
            toc.append([1, label, p])
    if len(toc) > 1:
        doc.set_toc(toc)

    out = DIST / f"{BOOK_TITLE}-黑白印刷版.pdf"
    doc.save(str(out), garbage=4, deflate=True)
    pages = doc.page_count
    doc.close()
    print(f"PDF written: {out} ({out.stat().st_size:,} bytes, {pages} pages, bookmarks={len(toc)})")
    return out, pages, len(toc)


def build_pdf(stats):
    chrome = find_chrome()
    cover_html, body_html = build_html(stats)
    cover_pdf, body_pdf = print_pdf_via_chrome(chrome, cover_html, body_html)
    out, pages, bookmarks = merge_pdf_and_bookmarks(cover_pdf, body_pdf, stats)
    # keep intermediate PDFs out of version control cleanup; remove to keep dist tidy
    for p in (cover_pdf, body_pdf, cover_html, body_html):
        try:
            p.unlink()
        except OSError:
            pass
    (DIST / "book-stats.json").write_text(json.dumps({
        "title": BOOK_TITLE,
        "subtitle": BOOK_SUBTITLE,
        "chapters": len(stats),
        "chinese_characters": sum(r["cn"] for r in stats),
        "total_characters": sum(r["chars"] for r in stats),
        "figures": len(list(FIGURES.glob("*.svg"))),
        "pdf_pages": pages,
        "pdf_bookmarks": bookmarks,
        "pdf_file": out.name,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="校验章节、字数和图片")
    ap.add_argument("--html", action="store_true", help="生成 HTML")
    ap.add_argument("--pdf", action="store_true", help="生成黑白打印 PDF")
    ap.add_argument("--all", action="store_true", help="执行校验、HTML 与 PDF")
    args = ap.parse_args()
    if not any(vars(args).values()):
        args.all = True
    if args.check or args.all or args.html or args.pdf:
        stats = check_book()
        generate_toc_md(stats)
    if args.html:
        build_html(stats)
    if args.pdf or args.all:
        build_pdf(stats)


if __name__ == "__main__":
    main()
