"""Guards on what a role did, as opposed to what it says it did.

Three checks live here: a filter that refuses file-changing shell
commands from read-only roles, a record of whether a role opened any
file content, and a tracker for the input files a task declares. The
shell filter is a static check that catches ordinary writes; it is not
an operating-system sandbox.
"""

import ast
import fnmatch
import json
import os
import re
import shlex

from . import verify

# ---------------------------------------------------------------- shell

_WRITE_COMMANDS = frozenset("""
rm rmdir mv cp ln touch mkdir mktemp tee dd truncate install shred unlink
chmod chown chgrp chattr patch ed ex vi vim nano split csplit zip gzip gunzip
bzip2 xz zstd 7z 7za mkfifo mknod rsync scp wget sponge libreoffice soffice
pdftoppm pdftocairo pdfimages pdfseparate pdfunite gs convert magick
pip pip3 apt apt-get npm make kill pkill killall eval source . exec sudo su
doas git perl ruby node nodejs php lua Rscript julia pwsh tclsh expect
""".split())
_PREFIXES = frozenset("""
if then else elif do while until ! { } time command builtin nohup env nice
stdbuf timeout xargs
""".split())
_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/fd/1",
                    "/dev/fd/2"})
MAX_COMMAND = 200_000  # longer commands are not parsed
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")

_PY_WRITE = re.compile(
    r"\bopen\s*\((?:[^()\n]|\([^()\n]*\))*,\s*(?:mode\s*=\s*)?"
    r"['\"][rbt+]*[wax+][rwxabt+]*['\"]"
    r"|\bopen\s*\([^)]*mode\s*=\s*['\"][rbt]*[wax+]"
    r"|\.(?:open)\s*\(\s*['\"][rbt]*[wax+][rwxabt+]*['\"]"
    r"|\b(?:ZipFile|TarFile)\s*\([^)]*,\s*(?:mode\s*=\s*)?['\"][wax]"
    r"|\.(?:write_text|write_bytes|write|writelines|save|savefig|to_excel"
    r"|to_parquet|to_pickle|to_file|unlink|rmdir|mkdir|makedirs|touch"
    r"|rmtree|copyfile|copytree|copy2|move|extractall|symlink_to"
    r"|hardlink_to|chmod|truncate|system|popen|imwrite|savetxt|savez)\s*\("
    # In-memory forms of these are removed by _py_in_memory first.
    r"|\.(?:to_csv|to_json|rename|extract|dump)\s*\("
    r"|\b(?:subprocess|shutil|tempfile|ctypes|importlib|__import__)\b"
    r"|(?<![.\w])(?:exec|eval)\s*\(|\bExcelWriter\b|\bos\.(?:remove|replace|link|symlink"
    r"|open|exec\w*|spawn\w*)\s*\(|\bfile\s*=\s*open\b"
)


def _split_heredocs(command):
    """Separates here-document bodies from the shell text."""
    lines, shell, bodies, i = command.split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        shell.append(_HEREDOC.sub(" ", line))
        i += 1
        for match in _HEREDOC.finditer(line):
            body = []
            while i < len(lines) and lines[i].strip() != match.group(2):
                body.append(lines[i])
                i += 1
            i += 1
            bodies.append("\n".join(body))
    return "\n".join(shell), bodies


def _scan(text):
    """Splits shell text into (segments, redirect targets, substitutions)."""
    segments, targets, inner = [], [], []
    buf, i, n = [], 0, len(text)
    quote = None

    def flush():
        seg = "".join(buf).strip()
        if seg:
            segments.append(seg)
        buf.clear()

    def substitution(start):
        depth, j = 1, start
        while j < n and depth:
            depth += {"(": 1, ")": -1}.get(text[j], 0)
            j += 1
        inner.append(text[start:j - 1])
        return j

    while i < n:
        c = text[i]
        if c == "\\" and quote != "'":
            buf.append(text[i:i + 2])
            i += 2
            continue
        if quote != "'" and text.startswith("$(", i):
            if text.startswith("$((", i):
                end = text.find("))", i)
                end = n if end < 0 else end + 2
                buf.append("0")
                i = end
                continue
            i = substitution(i + 2)
            buf.append("SUB")
            continue
        if quote != "'" and c == "`":
            end = text.find("`", i + 1)
            end = n if end < 0 else end
            inner.append(text[i + 1:end])
            buf.append("SUB")
            i = end + 1
            continue
        if quote:
            if c == quote:
                quote = None
            buf.append(c)
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif c == "#" and (not buf or buf[-1][-1:].isspace()):
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        elif text.startswith("<(", i):
            i = substitution(i + 2)
            buf.append("SUB")
            continue
        elif c == ">":
            j = i + 1
            while j < n and text[j] in ">|":
                j += 1
            dup = j < n and text[j] == "&"
            if dup:
                j += 1
            while j < n and text[j] in " \t":
                j += 1
            k = j
            while k < n and text[k] not in " \t\n;|&()<>":
                k += 1
            target = text[j:k].strip("'\"")
            if not (dup and re.fullmatch(r"\d+|-", target)):
                targets.append(target)
            while buf and buf[-1][-1:].isdigit():
                buf[-1] = buf[-1][:-1]
                if not buf[-1]:
                    buf.pop()
            if buf and buf[-1].endswith("&"):
                buf[-1] = buf[-1][:-1]
            i = k
            continue
        elif c in ";\n|&()":
            flush()
        else:
            buf.append(c)
        i += 1
    flush()
    return segments, targets, inner


def _words(segment):
    segment = re.sub(r"(?:^|(?<=\s))\d?<(?!<)\s*[^\s<]+", " ", segment)
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _command(words):
    """Drops assignments, keywords and wrappers in front of a command."""
    i, wrapped = 0, False
    while i < len(words):
        w = words[i]
        if re.match(r"^[A-Za-z_]\w*=", w):
            i += 1
        elif os.path.basename(w) in _PREFIXES:
            wrapped = True
            i += 1
        elif wrapped and (w.startswith("-") or re.fullmatch(r"[\d.]+[smh]?|\{\}", w)):
            i += 2 if w in ("-n", "-I", "-P", "-L", "-d", "-k", "-s") else 1
        else:
            break
    return (os.path.basename(words[i]), words[i + 1:]) if i < len(words) else ("", [])


def _operands(args, valued=()):
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in valued:
            skip = True
        elif a == "-" or not a.startswith("-"):
            out.append(a)
    return out


def _short_flag(args, letters):
    return any(re.fullmatch(r"-[A-Za-z]*[%s][A-Za-z]*" % letters, a) for a in args)


_STDOUT_WRITE = re.compile(r"\b(?:stdout|stderr|buffer|buf|out|stream|StringIO\(\))\.write(?:lines)?\s*\(")


_STREAMS = ("stdout", "stderr")


def _is_stream(node):
    if isinstance(node, ast.Attribute):
        return node.attr in _STREAMS or (
            node.attr == "buffer" and _is_stream(node.value))
    if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
        return node.args[0].value == "/dev/stdout"
    return False


def _in_memory(call):
    """Whether a call that shares a writer's name only returns a value."""
    func = call.func
    attr, owner = func.attr, func.value
    kw = {k.arg: k.value for k in call.keywords}
    if None in kw or any(isinstance(a, ast.Starred) for a in call.args):
        return False
    owner_name = getattr(owner, "id", "")
    if attr in ("to_csv", "to_json"):
        target = call.args[0] if call.args else kw.get("path_or_buf")
        return target is None or _is_stream(target)
    if attr == "rename":
        return owner_name != "os" and bool(
            kw.keys() & {"columns", "index", "mapper", "axis", "inplace"})
    if attr == "extract":
        return getattr(owner, "attr", "") == "str"
    if attr == "dump":
        target = call.args[1] if len(call.args) > 1 else (
            kw.get("stream") or kw.get("fp"))
        if target is None:
            return owner_name == "yaml" and len(call.args) == 1
        return _is_stream(target)
    return False


def _py_in_memory(code):
    """Masks calls that cannot write, so the pattern below skips them."""
    code = re.sub(r"\bimportlib\.util\.find_spec\b|\bimportlib\.metadata\b"
                  r"|\bfrom\s+importlib(?:\.util)?\s+import\s+(?:find_spec|metadata)\b"
                  r"|\bshutil\.(?:which|disk_usage|get_terminal_size)\b", "probe", code)
    # A plain import is harmless; any other use of the module still counts.
    code = re.sub(r"(?m)^([ \t]*import[ \t]+)([^;\n#]*)", lambda m: m.group(1) + re.sub(
        r"\b(?:importlib(?:\.util)?|shutil)\b(?!\s+as\b)", "probe", m.group(2)), code)
    if not re.search(r"\.(?:to_csv|to_json|rename|extract|dump)\s*\(", code):
        return code
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return code
    lines = [ln.encode("utf-8") for ln in code.split("\n")]
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and _in_memory(node)):
            row, end = node.func.end_lineno - 1, node.func.end_col_offset
            size = len(node.func.attr)
            if row < len(lines) and lines[row][end - size:end] == node.func.attr.encode():
                lines[row] = lines[row][:end - size] + b"_" * size + lines[row][end:]
    return b"\n".join(lines).decode("utf-8", "replace")


def _py_write(code):
    return _PY_WRITE.search(_STDOUT_WRITE.sub("", _py_in_memory(code)))


_PIP_READS = ("list", "show", "freeze", "check", "inspect", "--version", "-V")
_GIT_READS = ("log", "status", "show", "diff", "ls-files", "ls-tree",
              "rev-parse", "blame", "shortlog", "--version")


def _reads_only(name, args):
    """Whether a usually writing command was called in an inspecting form."""
    first = args[0] if args else ""
    if args in (["--version"], ["--help"]) and name not in ("eval", "source", ".", "exec"):
        return True
    if name in ("pip", "pip3"):
        return first in _PIP_READS
    if name == "git":
        return first in _GIT_READS and not any(
            a.startswith(("--output", "--ext-diff")) for a in args)
    if name in ("gzip", "gunzip", "bzip2", "xz", "zstd"):
        return any(a in ("--stdout", "--to-stdout", "--list", "--test") for a in args) \
            or _short_flag(args, "clt")
    if name == "pdfimages":
        return "-list" in args
    if name in ("7z", "7za"):
        return first in ("l", "t")
    if name in ("source", "."):
        return len(args) == 1 and first.endswith("bin/activate")
    if name == "exec":
        return not args
    return False


def _awk_writes(prog):
    prog = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', prog)
    if re.search(r"\bsystem\s*\(", prog):
        return True
    for stmt in re.split(r"[;}\n]", prog):
        hit = re.search(r"\bprintf?\b", stmt)
        if hit:
            rest = re.sub(r"\([^()]*\)", "", stmt[hit.end():])
            if re.search(r"[>|]", rest):
                return True
    return False


def _segment_write(segment, bodies, depth):
    words = _words(segment)
    if words[:1] == ["command"] and words[1:2] in (["-v"], ["-V"]):
        return None  # only asks whether a program exists
    name, args = _command(words)
    if not name:
        return None
    if name in _WRITE_COMMANDS:
        if _reads_only(name, args):
            return None
        return f"`{name}` can change files"
    if name == "SUB" or name.startswith("$"):
        return "a computed command name cannot be checked"
    if name in ("bash", "sh", "dash", "zsh", "ksh"):
        if args == ["--version"]:
            return None
        for idx, a in enumerate(args):
            if re.fullmatch(r"-[a-z]*c[a-z]*", a) and idx + 1 < len(args):
                return write_reason(args[idx + 1], depth + 1)
        return f"`{name}` running a script cannot be checked"
    if re.fullmatch(r"python[\d.]*|ipython", name):
        code = list(bodies)
        args = ["-c" if re.fullmatch(r"-[IBuEsSq]+c", a) else a for a in args]
        if "<<<" in segment and "-c" not in args:
            code += args
            args = []
        if "-c" in args:
            code += args[args.index("-c") + 1:args.index("-c") + 2]
        elif "-m" in args:
            module = (args[args.index("-m") + 1:] or [""])[0]
            rest = args[args.index("-m") + 2:]
            if module == "json.tool" and len(_operands(rest, ("--indent",))) <= 1:
                return None
            if module == "pip" and rest[:1] and rest[0] in _PIP_READS:
                return None
            if module in ("zipfile", "tarfile") and rest[:1] in (["-l"], ["--list"]):
                return None
            if module in ("site", "sysconfig", "platform") and not rest:
                return None
            return f"`python -m {module}` cannot be checked"
        elif _operands(args, ("-W", "-X"))[:1] not in ([], ["-"]):
            if not any(a in ("-V", "--version") for a in args):
                return "running a script file cannot be checked"
        elif not bodies:
            code += [segment]
        for chunk in code:
            hit = _py_write(chunk)
            if hit:
                return f"`{hit.group(0).strip()}` in Python can change files"
        return None
    if name in ("sed", "gsed"):
        if any(a.startswith("--in-place") or re.match(r"-[nErsuz]*i", a) for a in args):
            return "`sed -i` changes files"
        if re.search(r"/[gpI\d]*w\s|^\d*w\s", " ".join(args)):
            return "`sed w` writes a file"
    if name in ("awk", "gawk", "mawk", "nawk"):
        prog = " ".join(args)
        if "inplace" in prog or _awk_writes(prog):
            return "this awk program can write files"
    if name == "find":
        for idx, a in enumerate(args):
            if a in ("-delete", "-fprint", "-fprint0", "-fprintf", "-fls"):
                return f"`find {a}` changes files"
            if a in ("-exec", "-execdir", "-ok", "-okdir"):
                sub = []
                for b in args[idx + 1:]:
                    if b in (";", "+"):
                        break
                    sub.append(b)
                hit = _segment_write(shlex.join(sub), bodies, depth + 1)
                if hit:
                    return hit
    if name == "sort" and any(a.startswith("--output") or re.match(r"-[A-Za-z]*o", a)
                              for a in args):
        return "`sort -o` writes a file"
    if name == "uniq" and len(_operands(args, ("-f", "-s", "-w"))) > 1:
        return "`uniq` with an output file writes it"
    if name == "unzip" and not (_short_flag(args, "lptZv")
                                or (args and args[0].startswith("-Z"))):
        return "`unzip` extracts files; use `unzip -l` or `unzip -p`"
    if name == "tar":
        flags = args[0].lstrip("-") if args else ""
        if "--list" not in args and ("t" not in flags or set(flags) & set("xcruA")):
            return "only `tar -t` listing is read-only"
    if name == "pdftotext":
        ops = _operands(args, ("-f", "-l", "-r", "-x", "-y", "-W", "-H", "-enc",
                               "-eol", "-opw", "-upw", "-fixed", "-colspacing"))
        if len(ops) < 2 or ops[1] not in ("-", "/dev/stdout"):
            return "`pdftotext` writes a file unless its output is `-`"
    if name == "curl" and any(a.startswith(("--output", "--remote-name", "--data",
                                            "--upload", "--form"))
                              or re.match(r"-[A-Za-z]*[oOdFTX]", a) for a in args):
        return "this curl call can write or change state"
    # `yq -o` picks an output format; `xmllint -o` names a file.
    flags = (("-i", "--inplace", "-s", "--split-exp") if name == "yq"
             else ("--output", "-o"))
    if name in ("yq", "xmllint") and any(a in flags for a in args):
        return f"`{name}` with that flag writes a file"
    return None


def write_reason(command, depth=0):
    """Why a shell command may change files, or None when it looks read-only."""
    if depth > 4:
        return "the command is nested too deeply to check"
    if len(str(command or "")) > MAX_COMMAND:
        return "the command is too long to check"
    shell, bodies = _split_heredocs(str(command or ""))
    segments, targets, inner = _scan(shell)
    for target in targets:
        if target not in _SINKS:
            return f"output redirection to `{target or '?'}` writes a file"
    for sub in inner:
        hit = write_reason(sub, depth + 1)
        if hit:
            return hit
    for segment in segments:
        hit = _segment_write(segment, bodies, depth)
        if hit:
            return hit
    if bodies and re.search(r"\|\s*(?:\S*/)?python", shell):
        hit = _py_write("\n".join(bodies))
        if hit:
            return f"`{hit.group(0).strip()}` in Python can change files"
    return None


def read_only_refusal(name, args):
    """The tool result refusing a file-changing call, or None to allow it."""
    if name in ("write_file", "edit_file", "write_spreadsheet",
                 "write_document", "write_pdf"):
        reason = f"`{name}` changes files"
    elif name == "bash":
        try:
            reason = write_reason(args.get("command"))
        except Exception:  # pylint: disable=broad-exception-caught
            reason = "the command could not be checked"
    else:
        return None
    if not reason:
        return None
    return (f"error: refused, this stage is read-only ({reason}). Only inspect "
            "files here; print to stdout (for example `pdftotext file.pdf -`, "
            "`unzip -p`, `python3 -c`). The working stage writes the files.")


def call_args(fn):
    """A tool call's arguments as a dict, empty when malformed."""
    raw = fn.get("arguments")
    if isinstance(raw, dict):
        return raw
    try:
        args = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return args if isinstance(args, dict) else {}


# ----------------------------------------------------------- inspection

_NO_CONTENT = frozenset("""
ls dir tree pwd echo printf true false : cd test [ [[ stat du df file wc sleep
which type whereis whoami id date uname env printenv export set mkdir touch
for in done fi esac case
""".split())


def reads_content(command, depth=0):
    """Whether a shell command plausibly opens file content."""
    if depth > 8 or len(str(command or "")) > MAX_COMMAND:
        return True
    shell, bodies = _split_heredocs(str(command or ""))
    segments, _, inner = _scan(shell)
    if any(reads_content(sub, depth + 1) for sub in inner):
        return True
    if re.search(r"(?<!<)<(?![<(])\s*[^\s<]", shell):
        return True
    for segment in segments:
        name, args = _command(_words(segment))
        if not name or name in _NO_CONTENT:
            continue
        if name == "find" and not any(a.startswith("-exec") for a in args):
            continue
        if name in ("cat", "tee") and not _operands(args) and (
                bodies or ">" in shell):
            continue  # only writes a here-document
        return True
    return False


def inspected(name, args, result):
    """Whether one finished tool call looked at file content."""
    text = str(result or "")
    if name == "read_file":
        return not text.startswith(("error:", "[binary file "))
    if name == "read_document":
        return not text.startswith("error:")
    if name == "inspect_visual":
        return not text.startswith(("error:", "inspect_visual failed",
                                    "inspect_visual error"))
    if name == "bash":
        if text.startswith("error:") or not reads_content(args.get("command")):
            return False
        head, _, body = text.partition("\n")
        # `grep` finding nothing exits 1 and is still an inspection; so is
        # a script that printed content and then exited nonzero.
        code = head.strip()
        if code == "exit code 0":
            return True
        if "No such file" in body or not code.startswith("exit code "):
            return False
        return code == "exit code 1" or (
            code not in ("exit code 126", "exit code 127") and bool(body.strip()))
    return False


# --------------------------------------------------------------- inputs

_INPUT_HEADING = re.compile(
    r"^(?:(?:provided|given|available|project|task|your)\s+)?"
    r"(?:inputs?|input (?:files|data|documents)|provided (?:files|data|documents"
    r"|materials)|(?:files|data|documents|materials) (?:provided|available)"
    r"|source (?:files|data|documents)|what you (?:have|are given)"
    r"|(?:available|given|provided) (?:resources|information))\b", re.I)
_ANY_HEADING = re.compile(r"^(#{1,4})\s+(.+)$", re.M)
_PLAIN_HEADING = re.compile(r"^\s*\**([A-Za-z][^\n]{0,90}?)\**:?\**\s*$")
_FILE_RE = re.compile(
    r"(?<![\w./-])[\w./-]{1,300}\.(?:md|txt|csv|tsv|json|jsonl|ya?ml|toml|ini|xlsx?|xlsm|xlsb|docx?"
    r"|pptx?|pdf|ifc|dxf|xml|html|eml|zip|png|jpe?g|webp|tiff?|dat|inp|parquet)"
    r"(?!\w)", re.I)
_READ_CUE = re.compile(
    r"\b(?:read|consult|review|inspect|examine|study|refer to|use|using|based on"
    r"|according to|given in|provided in|described in|defined in|specified in"
    r"|listed in|found in|contained in|inputs?(?: files?)?(?: is| are)?:?)"
    r"(?:\s+(?:the|from|in|data|file|files|contents?|of|first|carefully))*"
    r"[\s:`\"'(*]*$", re.I)
_SKIP_CUE = re.compile(
    r"\b(?:unusable|unavailable|not available|not used|do not (?:use|read|open|run)"
    r"|don't (?:use|read|open)|ignore|optional(?:ly)?|does not apply|cannot connect"
    r"|distractor|decoy|for reference only|you may|e\.g\.|for example|such as)\b",
    re.I)
_FOLDER_RE = re.compile(r"(?<![\w./-])(/?(?:[\w.-]{1,100}/){1,20})(?![\w.-])")
_GLOB_RE = re.compile(r"(?<![\w./*?-])[\w./*?-]{1,300}")
_BULK_READ = re.compile(
    r"\b(?:glob|rglob|iglob|listdir|iterdir|scandir|walk)\b|\bgrep\s+(?:-\S+\s+){0,5}(?:-\w*[rR]|--recursive)"
    r"|\brg\b|-exec|\bxargs\b|\$\(|\bfor\s+\w+\s+in\b")
MAX_INPUTS = 12


def _input_sections(text):
    """Bodies (with their heading) of the sections that declare inputs."""
    heads = list(_ANY_HEADING.finditer(text))
    out = []
    for i, head in enumerate(heads):
        if not _INPUT_HEADING.match(head.group(2).strip("* ")) or re.search(
                r"\b(?:outputs?|deliverables?)\b", head.group(2), re.I):
            continue
        end = len(text)
        for nxt in heads[i + 1:]:
            if len(nxt.group(1)) <= len(head.group(1)):
                end = nxt.start()
                break
        out.append(text[head.start():end])
    if heads:
        return out
    # Plain-text instructions: a bare heading line, ended by the next one.
    lines, current = text.splitlines(), None
    for i, line in enumerate(lines):
        s = line.strip()
        alone = (i == 0 or not lines[i - 1].strip()) and (
            i + 1 == len(lines) or not lines[i + 1].strip())
        if _INPUT_HEADING.match(s.strip("* ")) and _PLAIN_HEADING.match(s) and (
                alone or s.endswith(":") or s.endswith(":**")):
            current = [line]
            out.append(current)
        elif current is not None:
            if re.match(r"\**(?:expected |required )?(?:outputs?|deliverables?)"
                        r"[^\n]{0,40}:\**$", s, re.I):
                current = None
            elif alone and len(s.split()) <= 6 and not s.endswith((".", ",", ";")) \
                    and not _FILE_RE.search(s) and not s.startswith(("-", "*")):
                current = None
            else:
                current.append(line)
    return ["\n".join(c) for c in out]


def _resolve(mention, paths, prefix):
    mention = mention[2:] if mention.startswith("./") else mention
    for cand in (prefix + mention, mention):
        if cand in paths:
            return cand
    hits = [p for p in paths if p.endswith("/" + mention)
            or (mention.startswith("/") and mention.endswith("/" + p))]
    return hits[0] if len(hits) == 1 else None


def declared_inputs(instruction, paths, deliverables=(), workdir=""):
    """Input files the instruction declares, as (files, folder_files).

    `files` are individually named inputs that exist in the inventory.
    `folder_files` are the files of a declared input folder, used only
    when no individual file is named.
    """
    text = instruction if isinstance(instruction, str) else ""
    known = set(paths or ())
    if not text or not known:
        return [], []
    root = verify.instruction_root(text, workdir)
    rel = verify._rel(root, workdir) if root != workdir else ""  # pylint: disable=protected-access
    prefix = rel + "/" if rel else ""
    outputs = {os.path.basename(p) for p in deliverables}

    def usable(path):
        return (path and os.path.basename(path) not in outputs
                and not verify._OUTPUT_DIR_RE.search(path))  # pylint: disable=protected-access

    files, folders = [], []

    def add(mention):
        path = _resolve(mention, known, prefix)
        if usable(path) and path not in files:
            files.append(path)

    for section in _input_sections(text):
        for block in re.split(r"\n(?=\s*(?:[-*]|\d+[.)])\s)|\n\s*\n", section):
            if _SKIP_CUE.search(block):
                continue
            for mention in _FILE_RE.findall(block):
                add(mention)
            folders += _FOLDER_RE.findall(block)
    for match in _FILE_RE.finditer(text):
        before = text[max(0, match.start() - 50):match.start()]
        if not _READ_CUE.search(before):
            continue
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        line = text[start:end if end >= 0 else len(text)]
        if not _SKIP_CUE.search(line):
            add(match.group(0))
    folder_files = []
    if not files:
        for folder in folders:
            folder = folder[2:] if folder.startswith("./") else folder
            for cand in (prefix + folder, folder):
                hits = sorted(p for p in known if p.startswith(cand) and usable(p))
                if hits:
                    folder_files += [h for h in hits if h not in folder_files]
                    break
    return files[:MAX_INPUTS], folder_files


class InputTracker:
    """Remembers which declared inputs the worker has opened."""

    def __init__(self, files, folder_files=()):
        self.files = list(files)
        self.folder_files = list(folder_files)
        self.seen = set()
        self.scripts = {}
        self.nudged = False

    def __bool__(self):
        return bool(self.files or self.folder_files)

    def _credit(self, text, bulk=False):
        globs = set()
        if bulk and "*" in text:
            # `a*b` and `**kwargs` are arithmetic or Python, not globs.
            globs = {g for g in _GLOB_RE.findall(text) if "*" in g and (
                g == "*" or (re.search(r"[/.]", g)
                             and not re.fullmatch(r"[\d.*]+", g)))}
        # A named glob says what was read; otherwise trust the sweep.
        sweep = bulk and (not globs or "*" in globs) and _BULK_READ.search(text)
        names = {os.path.basename(g.rstrip("/")) for g in globs}
        for path in self.files + self.folder_files:
            base = os.path.basename(path)
            if base in text or sweep or any(
                    fnmatch.fnmatch(base, g) for g in names):
                self.seen.add(path)

    def observe(self, name, args):
        """Credits the inputs one worker tool call refers to."""
        if name in ("read_file", "read_document", "inspect_visual", "edit_file"):
            # A failed attempt counts too: nagging cannot fix a bad file.
            self._credit(str(args.get("path") or ""))
            script = os.path.basename(str(args.get("path") or ""))
            if name == "edit_file" and script in self.scripts:
                self.scripts[script] += "\n" + str(args.get("new_text") or "")
        elif name == "record_fact":
            self._credit(str(args.get("source") or ""))
        elif name == "write_file":
            path = str(args.get("path") or "")
            if path.lower().endswith((".py", ".sh", ".r", ".js", ".m", ".jl")):
                self.scripts[os.path.basename(path)] = str(args.get("content") or "")
        elif name == "bash":
            command = str(args.get("command") or "")
            if not reads_content(command):
                return
            # A script may import helper modules the worker also wrote.
            pending = dict(self.scripts)
            while pending:
                used = [s for s in pending if s in command or re.search(
                    r"(?:\bimport|-m|\bfrom)\s+(?:[\w.]*\.)?%s\b"
                    % re.escape(os.path.splitext(s)[0]), command)]
                if not used:
                    break
                command += "".join("\n" + pending.pop(s) for s in used)
            self._credit(command, bulk=True)

    def missing(self):
        if self.files:
            return [p for p in self.files if p not in self.seen]
        if self.folder_files and not self.seen:
            return self.folder_files[:5]
        return []

    def objection(self):
        """One reminder naming unread inputs, at most once per run."""
        missing = self.missing()
        if self.nudged or not missing:
            return None
        self.nudged = True
        what = ("these input files the task declares: " if self.files
                else "any file in the input folder the task declares, such as: ")
        return Reminder("You have not opened " + what + ", ".join(missing) + ". Read "
                "them now with read_file, inspect_visual or bash, correct your "
                "deliverables wherever they disagree with those inputs, then "
                "give your summary. If you already used them another way, or "
                "they are not needed, add one line saying so. Either way, "
                "reply with your complete summary again: only your last "
                "reply is kept.")


# ------------------------------------------------------------ fix rounds

_KNOWN_READERS = _NO_CONTENT | frozenset("""
cat tac head tail less more grep egrep fgrep rg diff cmp comm cut sort uniq tr
nl od xxd hexdump strings jq column fold fmt paste join basename dirname
realpath readlink find sed awk gawk mawk md5sum sha256sum cksum pdfinfo
pdftotext unzip tar identify seq expr bc read
""".split())


def may_write(command):
    """Generous test for whether a fix-round command could change files."""
    if write_reason(command):
        return True
    shell, bodies = _split_heredocs(str(command or ""))
    segments, _, inner = _scan(shell)
    if any(may_write(sub) for sub in inner):
        return True
    for segment in segments:
        name, args = _command(_words(segment))
        if not name or name in _KNOWN_READERS:
            continue
        if re.fullmatch(r"python[\d.]*", name) and ("-c" in args or bodies):
            continue
        return True  # an unknown program may be the task's own generator
    return False


class Reminder(str):
    """An advisory nudge: the answer it interrupted is worth keeping."""
