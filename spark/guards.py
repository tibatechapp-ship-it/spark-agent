"""Guards on what a role did, as opposed to what it says it did.

Three checks live here: a filter that refuses file-changing shell
commands from read-only roles, a record of whether a role opened any
file content, and a tracker for the input files a task declares. The
shell filter is a static check that catches ordinary writes; it is not
an operating-system sandbox.
"""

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
_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")

_PY_WRITE = re.compile(
    r"\bopen\s*\((?:[^()\n]|\([^()\n]*\))*,\s*(?:mode\s*=\s*)?"
    r"['\"][rbt+]*[wax+][rwxabt+]*['\"]"
    r"|\bopen\s*\([^)]*mode\s*=\s*['\"][rbt]*[wax+]"
    r"|\.(?:open)\s*\(\s*['\"][rbt]*[wax+][rwxabt+]*['\"]"
    r"|\b(?:ZipFile|TarFile)\s*\([^)]*,\s*(?:mode\s*=\s*)?['\"][wax]"
    r"|\.(?:write_text|write_bytes|write|writelines|save|savefig|to_csv|to_excel"
    r"|to_json|to_parquet|to_pickle|to_file|unlink|rmdir|mkdir|makedirs|touch"
    r"|rename|rmtree|copyfile|copytree|copy2|move|extractall|extract|symlink_to"
    r"|hardlink_to|chmod|truncate|system|popen|imwrite|savetxt|savez|dump)\s*\("
    r"|\b(?:subprocess|shutil|tempfile|ctypes|importlib|__import__)\b"
    r"|\b(?:exec|eval)\s*\(|\bExcelWriter\b|\bos\.(?:remove|replace|link|symlink"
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
            joined = re.sub(r"(?:\d+|&)$", "", "".join(buf))
            buf[:] = [joined]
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


def _py_write(code):
    return _PY_WRITE.search(_STDOUT_WRITE.sub("", code))


def _segment_write(segment, bodies, depth):
    words = _words(segment)
    name, args = _command(words)
    if not name:
        return None
    if name in _WRITE_COMMANDS:
        return f"`{name}` can change files"
    if name == "SUB" or name.startswith("$"):
        return "a computed command name cannot be checked"
    if name in ("bash", "sh", "dash", "zsh", "ksh"):
        for idx, a in enumerate(args):
            if re.fullmatch(r"-[a-z]*c[a-z]*", a) and idx + 1 < len(args):
                return write_reason(args[idx + 1], depth + 1)
        return f"`{name}` running a script cannot be checked"
    if re.fullmatch(r"python[\d.]*|ipython", name):
        code = list(bodies)
        if "-c" in args:
            code += args[args.index("-c") + 1:args.index("-c") + 2]
        elif "-m" in args:
            module = (args[args.index("-m") + 1:] or [""])[0]
            rest = args[args.index("-m") + 2:]
            if module == "json.tool" and len(_operands(rest, ("--indent",))) <= 1:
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
        if "inplace" in prog or re.search(r"\bprintf?\b[^;}]*[>|]|\bsystem\s*\(", prog):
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
    if name == "unzip" and not _short_flag(args, "lptZv"):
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
    if name in ("yq", "xmllint") and any(a in ("-i", "--inplace", "--output", "-o")
                                         for a in args):
        return f"`{name}` with that flag writes a file"
    return None


def write_reason(command, depth=0):
    """Why a shell command may change files, or None when it looks read-only."""
    if depth > 4:
        return "the command is nested too deeply to check"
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
    if name in ("write_file", "edit_file"):
        reason = f"`{name}` changes files"
    elif name == "bash":
        reason = write_reason(args.get("command"))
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


def reads_content(command):
    """Whether a shell command plausibly opens file content."""
    shell, bodies = _split_heredocs(str(command or ""))
    segments, _, inner = _scan(shell)
    if any(reads_content(sub) for sub in inner):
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
    if name == "inspect_visual":
        return not text.startswith(("error:", "inspect_visual failed",
                                    "inspect_visual error"))
    if name == "bash":
        if text.startswith("error:") or not reads_content(args.get("command")):
            return False
        head, _, body = text.partition("\n")
        # `grep` finding nothing exits 1 and is still an inspection.
        return head.strip() == "exit code 0" or (
            head.strip() == "exit code 1" and "No such file" not in body)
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
    r"[\w./-]+\.(?:md|txt|csv|tsv|json|jsonl|ya?ml|toml|ini|xlsx?|xlsm|xlsb|docx?"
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
_FOLDER_RE = re.compile(r"(?<![\w./-])(/?(?:[\w.-]+/)+)(?![\w.-])")
_BULK_READ = re.compile(
    r"\b(?:glob|rglob|iglob|listdir|iterdir|scandir|walk)\b|\bgrep\s+-\w*[rR]"
    r"|\brg\b|-exec|\bxargs\b|\$\(|\bfor\s+\w+\s+in\b")
MAX_INPUTS = 12


def _input_sections(text):
    """Bodies (with their heading) of the sections that declare inputs."""
    heads = list(_ANY_HEADING.finditer(text))
    out = []
    for i, head in enumerate(heads):
        if not _INPUT_HEADING.match(head.group(2).strip("* ")):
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
            if alone and len(s.split()) <= 6 and not s.endswith((".", ",", ";")) \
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
        globs = [g for g in re.findall(r"[\w./*?-]*\*[\w./*?-]*", text)
                 if len(g.strip("*/")) > 0] if bulk else []
        sweep = bulk and not globs and _BULK_READ.search(text)
        for path in self.files + self.folder_files:
            base = os.path.basename(path)
            if base in text or sweep or any(
                    fnmatch.fnmatch(base, os.path.basename(g)) for g in globs):
                self.seen.add(path)

    def observe(self, name, args):
        """Credits the inputs one worker tool call refers to."""
        if name in ("read_file", "inspect_visual", "edit_file"):
            # A failed attempt counts too: nagging cannot fix a bad file.
            self._credit(str(args.get("path") or ""))
        elif name == "write_file":
            path = str(args.get("path") or "")
            if path.lower().endswith((".py", ".sh", ".r", ".js", ".m", ".jl")):
                self.scripts[os.path.basename(path)] = str(args.get("content") or "")
        elif name == "bash":
            command = str(args.get("command") or "")
            if not reads_content(command):
                return
            for script, body in self.scripts.items():
                if script in command:
                    command += "\n" + body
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
        return ("You have not opened " + what + ", ".join(missing) + ". Read "
                "them now with read_file, inspect_visual or bash, correct your "
                "deliverables wherever they disagree with those inputs, then "
                "give your summary. If you already used them another way, say "
                "how in your summary.")
