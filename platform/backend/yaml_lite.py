# -*- coding: utf-8 -*-
"""kubernetes YAML 子集解析与多文档拆分（仅标准库）
支持：嵌套 mapping / sequence / 标量（字符串、数字、布尔、null）/ 行内 [] {} / | 与 > 块标量 / 注释
"""
import json
import re


class YamlError(ValueError):
    pass


def _strip_comment(line):
    out = []
    q = None
    i = 0
    while i < len(line):
        ch = line[i]
        if q:
            out.append(ch)
            if ch == q:
                if q == "'" and i + 1 < len(line) and line[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                q = None
            elif ch == "\\" and q == '"' and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
        else:
            if ch in "'\"":
                q = ch
                out.append(ch)
            elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
                break
            else:
                out.append(ch)
        i += 1
    return "".join(out)


def _split_top(s, sep=","):
    """按顶层分隔符切分（忽略引号与嵌套括号内的分隔符）"""
    out, buf, depth, q, i = [], [], 0, None, 0
    while i < len(s):
        ch = s[i]
        if q:
            buf.append(ch)
            if ch == q:
                if q == "'" and i + 1 < len(s) and s[i + 1] == "'":
                    buf.append("'"); i += 2; continue
                q = None
            elif ch == "\\" and q == '"' and i + 1 < len(s):
                buf.append(s[i + 1]); i += 2; continue
        else:
            if ch in "'\"":
                q = ch; buf.append(ch)
            elif ch in "[{":
                depth += 1; buf.append(ch)
            elif ch in "]}":
                depth -= 1; buf.append(ch)
            elif ch == sep and depth == 0:
                out.append("".join(buf).strip()); buf = []
            else:
                buf.append(ch)
        i += 1
    if "".join(buf).strip() or out:
        out.append("".join(buf).strip())
    return out


def _flow(s):
    """解析 YAML 流式集合：{k: v, ...} 或 [a, b, ...]（宽松，允许未加引号的 key / 嵌套）"""
    s = s.strip()
    if s.startswith("{"):
        try:
            return json.loads(s)
        except Exception:
            pass
        if not s.endswith("}"):
            return s
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out = {}
        for part in _split_top(inner, ","):
            if not part:
                continue
            k, v = _split_kv(part)
            out[str(_scalar(k) if k[:1] in "'\"" else k)] = _flow(v) if v[:1] in "[{" else _scalar(v)
        return out
    if s.startswith("["):
        try:
            return json.loads(s)
        except Exception:
            pass
        if not s.endswith("]"):
            return s
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_flow(p) if p[:1] in "[{" else _scalar(p) for p in _split_top(inner, ",")]
    return s


def _split_kv(part):
    """把 "key: value" 按首个顶层冒号（后跟空白或结尾）切分；无冒号则返回 (part, '')"""
    depth, q, i = 0, None, 0
    while i < len(part):
        ch = part[i]
        if q:
            if ch == q:
                q = None
            elif ch == "\\" and q == '"':
                i += 1
        else:
            if ch in "'\"":
                q = ch
            elif ch in "[{(":
                depth += 1
            elif ch in "]})":
                depth -= 1
            elif ch == ":" and depth == 0 and (i + 1 >= len(part) or part[i + 1] in " \t"):
                return part[:i].strip(), part[i + 1:].strip()
        i += 1
    return part.strip(), ""


def _scalar(s):
    s = s.strip()
    if s == "":
        return None
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            return json.loads(s)
        except Exception:
            return s[1:-1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if s[0] in "[{":
        v = _flow(s)
        return v
    if re.match(r"^[-+]?\d+$", s) and not re.match(r"^[-+]?0\d", s):
        try:
            return int(s)
        except Exception:
            return s
    if re.match(r"^[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$", s):
        try:
            return float(s)
        except Exception:
            return s
    return s


class _Parser:
    def __init__(self, lines):
        self.lines = lines  # [(indent, text)] 已去注释与空行
        self.i = 0

    def peek(self):
        return self.lines[self.i] if self.i < len(self.lines) else None

    def parse_block(self, indent):
        ln = self.peek()
        if ln is None or ln[0] < indent:
            return None
        if ln[1].startswith("- ") or ln[1] == "-":
            return self.parse_list(ln[0])
        return self.parse_map(ln[0])

    def parse_list(self, indent):
        out = []
        while True:
            ln = self.peek()
            if ln is None or ln[0] != indent or not (ln[1].startswith("- ") or ln[1] == "-"):
                break
            self.i += 1
            rest = ln[1][2:].strip() if ln[1].startswith("- ") else ""
            if not rest:
                nxt = self.peek()
                if nxt is not None and nxt[0] > indent:
                    out.append(self.parse_block(nxt[0]))
                else:
                    out.append(None)
                continue
            if re.match(r"^(\"[^\"]+\"|'[^']+'|[^:'\"{\[]+?)\s*:(\s|$)", rest):
                # inline mapping item "- key: value"
                item_indent = indent + 2
                self.i -= 1
                # 临时把首行改写为 indent+2 的映射行
                self.lines[self.i] = (item_indent, rest)
                out.append(self.parse_map(item_indent))
                continue
            out.append(self.parse_inline_value(rest, indent))
        return out

    def parse_map(self, indent):
        out = {}
        while True:
            ln = self.peek()
            if ln is None or ln[0] != indent:
                break
            text = ln[1]
            if text.startswith("- "):
                break
            m = re.match(r"^(\"[^\"]+\"|'[^']+'|[^:]+?)\s*:(\s+|$)(.*)$", text)
            if not m:
                raise YamlError("无法解析第 %d 行附近: %s" % (self.i + 1, text[:60]))
            key = m.group(1).strip()
            if len(key) >= 2 and key[0] == key[-1] and key[0] in "'\"":
                key = key[1:-1]
            rest = m.group(3).strip()
            self.i += 1
            if rest == "":
                nxt = self.peek()
                if nxt is not None and (nxt[0] > indent or (nxt[0] == indent and (nxt[1].startswith("- ") or nxt[1] == "-"))):
                    out[key] = self.parse_block(nxt[0])
                else:
                    out[key] = None
            else:
                val = self.parse_inline_value(rest, indent)
                # 行内 mapping 的后续缩进续行（如 labels: {app: demo} 换行展开）
                nxt = self.peek()
                if nxt is not None and nxt[0] > indent and not (nxt[1].startswith("- ") or nxt[1] == "-"):
                    sub = self.parse_map(nxt[0])
                    if isinstance(sub, dict):
                        merged = {}
                        if isinstance(val, dict):
                            merged.update(val)
                        elif isinstance(val, str) and val.strip().startswith("{"):
                            try:
                                merged = json.loads(val.replace("'", '"'))
                            except Exception:
                                merged = {}
                        merged.update(sub)
                        val = merged
                out[key] = val
        return out

    def parse_inline_value(self, rest, indent):
        return _scalar(rest)


def parse(text):
    """解析单个 YAML 文档为 Python 对象"""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # 先处理块标量（| >），把内容合并为带转义字符串
    processed = []  # (indent, text)
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        if line.strip() in ("---", "..."):
            i += 1
            continue
        stripped = _strip_comment(line).rstrip()
        if not stripped.strip():
            i += 1
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        if "\t" in stripped[:indent + 1]:
            stripped = stripped.replace("\t", "  ")
        txt = stripped.strip()
        # 块标量
        m = re.match(r"^(.*?:)\s*([|>])([-+]?)\s*$", txt)
        if m:
            prefix = stripped[:indent] + m.group(1)
            style = m.group(2)
            chomp = m.group(3)
            base_indent = indent
            block = []
            i += 1
            blk_indent = None
            while i < len(raw_lines):
                bl = raw_lines[i]
                if not bl.strip():
                    block.append("")
                    i += 1
                    continue
                bi = len(bl) - len(bl.lstrip(" "))
                if bi <= base_indent:
                    break
                if blk_indent is None:
                    blk_indent = bi
                block.append(bl[blk_indent:] if len(bl) >= blk_indent else bl.lstrip(" "))
                i += 1
            while block and block[-1] == "" and chomp != "+":
                block.pop()
            sep = "\n" if style == "|" else " "
            val = sep.join(block)
            if chomp != "-" and not val.endswith("\n"):
                val += "\n"
            processed.append((indent, prefix + " " + json.dumps(val, ensure_ascii=False)))
            continue
        processed.append((indent, txt))
        i += 1
    if not processed:
        return None
    p = _Parser(processed)
    return p.parse_block(processed[0][0])


def parse_all(text):
    """解析多文档 YAML（--- 分隔）"""
    docs = []
    cur = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.strip() == "---":
            if cur:
                docs.append("\n".join(cur))
                cur = []
            continue
        cur.append(line)
    if cur:
        docs.append("\n".join(cur))
    out = []
    for d in docs:
        if not d.strip() or all(not _strip_comment(l).strip() for l in d.split("\n")):
            continue
        obj = parse(d)
        if obj is not None:
            out.append(obj)
    return out
