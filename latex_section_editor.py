#!/usr/bin/env python3
"""
LaTeX Project Browser/Editor — v3.14
Optimizations:
- Detect the bibliography section
- Select all in the Editor window 
- File picker roots are OS-aware:
  * For File (mode=tex): only show Windows drives (on Windows) or WSL mounts /mnt/<drive> (on POSIX). No generic POSIX roots.
  * For engine (mode=engine): on POSIX, show typical bin dirs (/usr/local/bin, /usr/bin, /bin); on Windows, drives.
- PDF (right-click): auto-detect LaTeX engines on POSIX using `which` (pdflatex, xelatex) and show a quick-select list.
  Falls back to manual browse if none found.
Keeps: wide title editor, abstract link color, appearance-ordered sections, backups, PDF preview, error overlay.

Run
---
1) `pip install flask` and it requires this Python3 module
2)  On a linux or WSL terminal `python3 latex_browser_editor.py` to start the backend server 
3)  On a browser, start the GUI by typing: http://127.0.0.1:5000/
4)  PDF button needs to install a working Latex, like MikTex, to compile file main.tex into main.pdf.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import string
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Set, Tuple

from flask import Flask, jsonify, request, Response, send_file


# ---------------------------
# App Setup & State
# ---------------------------

@dataclass
class SessionState:
    project_root: Optional[Path] = None  # directory containing main.tex
    main_tex: Optional[Path] = None
    latex_engine_path: Optional[str] = None  # full path to pdflatex/xelatex (verbatim, NOT resolved)


def create_app() -> Flask:
    app = Flask(__name__)
    state = SessionState()

    # ---------------- Utilities ----------------

    def dbg(*args):
        print("[DBG]", *args, flush=True)

    def tex_project_sanity() -> Tuple[Path, Path]:
        if not state.project_root or not state.main_tex:
            raise ValueError("Project not initialized: select a main.tex via File → Choose.")
        if not state.main_tex.exists():
            raise ValueError(f"Selected main.tex no longer exists: {state.main_tex}")
        return state.project_root, state.main_tex

    def safe_under_project(p: Path) -> Path:
        root, _ = tex_project_sanity()
        rp = p.resolve()
        if not str(rp).startswith(str(root.resolve())):
            raise ValueError(f"Path escapes project root: {rp}")
        return rp

    def detect_newline_style(text: str) -> str:
        return "\r\n" if "\r\n" in text else "\n"

    # --- Cross-environment path coercion (Windows <-> WSL/POSIX) ---

    WIN_DRIVE_RE = re.compile(r'^([A-Za-z]):[\\/](.*)$')
    WSL_MNT_RE = re.compile(r'^/mnt/([a-zA-Z])/(.*)$')

    def coerce_existing_file_or_error(p_str: str) -> Path:
        """
        Try the given path; if it doesn't exist, try translating between Windows and WSL/POSIX forms.
        Returns a Path that exists() and is_file(), or raises ValueError with details.
        """
        tried: List[str] = []
        candidates: List[str] = []
        if not p_str:
            raise ValueError("No path provided.")
        candidates.append(p_str)

        # If server is POSIX (incl. WSL), accept Windows paths by mapping D:\foo -> /mnt/d/foo
        if os.name != 'nt':
            m = WIN_DRIVE_RE.match(p_str)
            if m:
                drive = m.group(1).lower()
                rest = m.group(2).replace('\\', '/')
                candidates.append(f"/mnt/{drive}/{rest}")
        else:
            # If server is Windows, accept WSL /mnt/d/foo -> D:\foo
            m = WSL_MNT_RE.match(p_str)
            if m:
                drive = m.group(1).upper()
                rest = m.group(2).replace('/', '\\')
                candidates.append(f"{drive}:\\{rest}")

        for cand in candidates:
            tried.append(cand)
            try:
                cp = Path(cand)
                if cp.exists() and cp.is_file():
                    return cp
            except Exception:
                pass
        raise ValueError(f"main.tex not found: {p_str} (tried: {', '.join(tried)})")

    # ---------------- Filesystem APIs (picker) ----------------

    @app.get('/api/roots')
    def api_roots():
        """Return root entries depending on mode:
        - mode=tex: Windows drives (on Windows) OR WSL /mnt/<drive> (on POSIX). No generic POSIX roots.
        - mode=engine: Windows drives (on Windows) OR typical POSIX bins (on POSIX).
        """
        mode = request.args.get('mode', 'tex')
        entries: List[dict] = []
        seen: Set[str] = set()

        def add(label: str, path: str):
            p = Path(path)
            if p.exists() and p.is_dir():
                key = str(p.resolve()) if p.exists() else str(p)
                if key not in seen:
                    entries.append({"label": label, "path": path, "is_dir": True})
                    seen.add(key)

        if mode == 'tex':
            if os.name == 'nt':
                # Windows: enumerate logical drives
                try:
                    import ctypes  # type: ignore
                    bitmask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
                    for i in range(26):
                        if bitmask & (1 << i):
                            d = f"{chr(65+i)}:/"
                            add(d.upper(), d)
                except Exception:
                    for d in string.ascii_uppercase:
                        probe = f"{d}:/"
                        if os.path.exists(probe):
                            add(probe.upper(), probe)
            else:
                # POSIX/WSL: only show WSL mounts /mnt/<drive>
                for d in string.ascii_lowercase:
                    m = f"/mnt/{d}"
                    if os.path.isdir(m):
                        add(f"{d.upper()}:/ (WSL)", m)
            return jsonify({'roots': entries})

        # mode == 'engine' (or others)
        if os.name == 'nt':
            # Let user browse to MikTeX executables
            try:
                import ctypes  # type: ignore
                bitmask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
                for i in range(26):
                    if bitmask & (1 << i):
                        d = f"{chr(65+i)}:/"
                        add(d.upper(), d)
            except Exception:
                for d in string.ascii_uppercase:
                    probe = f"{d}:/"
                    if os.path.exists(probe):
                        add(probe.upper(), probe)
        else:
            # POSIX typical bins
            for pth in ["/usr/local/bin", "/usr/bin", "/bin"]:
                add(pth, pth)
        return jsonify({'roots': entries})

    @app.get('/api/list')
    def api_list():
        path = request.args.get('path', '')
        mode = request.args.get('mode', 'tex')
        if not path:
            return jsonify({'error': 'path required'}), 400
        p = Path(path)
        if not p.exists():
            return jsonify({'error': f'not found: {path}'}), 404
        if not p.is_dir():
            return jsonify({'error': f'not a directory: {path}'}), 400

        items: List[dict] = []
        try:
            for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                show = child.is_dir()
                if mode == 'tex' and child.suffix.lower() == '.tex':
                    show = True
                elif mode == 'engine':
                    if os.name == 'nt':
                        if child.suffix.lower() == '.exe':
                            show = True
                    else:
                        if child.is_file() and os.access(child, os.X_OK):
                            # Filter to likely engines
                            bn = child.name.lower()
                            if bn in ('xelatex', 'pdflatex', 'lualatex', 'latexmk'):
                                show = True
                if show:
                    items.append({
                        'label': child.name + ('/' if child.is_dir() else ''),
                        'path': str(child),
                        'is_dir': child.is_dir()
                    })
        except PermissionError:
            return jsonify({'error': 'permission denied'}), 403
        return jsonify({'items': items})

    # --------- Engine detection via `which` on POSIX ---------

    @app.get('/api/engines/detect')
    def api_detect_engines():
        if os.name == 'nt':
            return jsonify({'posix': False, 'candidates': []})
        found: List[str] = []
        for exe in ['pdflatex', 'xelatex','lualatex', 'latexmk']:
            try:
                cp = subprocess.run(['which', exe], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                path = cp.stdout.strip()
                if cp.returncode == 0 and path and os.path.isfile(path):
                    found.append(path)
            except Exception:
                pass
        # Deduplicate preserving order
        dedup = []
        seen = set()
        for x in found:
            if x not in seen:
                dedup.append(x)
                seen.add(x)
        return jsonify({'posix': True, 'candidates': dedup})

    # ---------------- LaTeX Parsing ----------------

    LINE_COMMENT_RE = re.compile(r"(?<!\\)%.*$")  # per-line comment stripper
    INPUT_RE = re.compile(r"\\(?:input|include)\s*\{\s*([^}]+?)\s*\}")
    TOP_SECTION_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{(.*?)\}")
    TITLE_RE = re.compile(r"\\title\{(.*?)\}", re.DOTALL)
    TITLE_CMD_RE = re.compile(r"\\title\s*\{")
    AUTHOR_RE = re.compile(r"\\author\{(.*?)\}", re.DOTALL)
    ABSTRACT_BEGIN_RE = re.compile(r"\\begin\{abstract\}")
    ABSTRACT_END_RE = re.compile(r"\\end\{abstract\}")
    ABSTRACT_BLOCK_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.DOTALL)
    # thebibliography environment
    BIB_BEGIN_RE = re.compile(r"\\begin\{thebibliography\}\s*(?:\{[^}]*\})?")
    BIB_END_RE   = re.compile(r"\\end\{thebibliography\}")


    def read_text(path: Path) -> str:
        with open(path, 'r', encoding='utf-8') as f:
            return f.read()

    def normalize_include(raw: str) -> str:
        raw = raw.strip()
        return raw if raw.endswith('.tex') else raw + '.tex'

    def expand_includes(start: Path) -> List[Path]:
        seen: Set[Path] = set()
        order: List[Path] = []

        def dfs(p: Path):
            rp = p.resolve()
            if rp in seen:
                return
            seen.add(rp)
            order.append(rp)
            try:
                text = read_text(rp)
            except Exception as e:
                print("read_text failed:", rp, e)
                return
            text_nc = "\n".join(LINE_COMMENT_RE.sub("", ln) for ln in text.splitlines())
            for m in INPUT_RE.finditer(text_nc):
                inc_rel = normalize_include(m.group(1))
                inc = (rp.parent / inc_rel).resolve()
                if inc.exists():
                    dfs(inc)
        dfs(start.resolve())
        return order

    def clean_tex_text(s: str) -> str:
        SIMPLE = [
            (re.compile(r"\\\\"), r"\\"),  # \\  →  \
            (re.compile(r"\\%"), "%"),
            (re.compile(r"\\_"), "_"),
            (re.compile(r"\\#"), "#"),
            (re.compile(r"\\&"), "&"),
            (re.compile(r"\\\$"), "$"),
            (re.compile(r"\\textit\{(.*?)\}"),  r"<em>\1</em>"),
            (re.compile(r"\\emph\{(.*?)\}"),    r"<em>\1</em>"),
            (re.compile(r"\\textbf\{(.*?)\}"),  r"<strong>\1</strong>"),
        ]
        s = s.strip()
        #Keep latex syntax as is
        #for rx, rep in SIMPLE:
        #    s = rx.sub(rep, s)
        return html.escape(s, quote=False)

    @dataclass
    class Node:
        title: str
        file: str
        line: int  # 1-based line number in original file

    @dataclass
    class Structure:
        title: Optional[str] = None
        title_file: Optional[str] = None
        title_line: Optional[int] = None
        author: Optional[str] = None
        abstract: Optional[str] = None  # first line only
        abstract_file: Optional[str] = None
        abstract_line: Optional[int] = None
        sections: List[Node] = field(default_factory=list)
        files: List[str] = field(default_factory=list)
        bib_section: bool = False 

    def parse_structure(main_file: Path) -> Structure:
        files = expand_includes(main_file)
        st = Structure(files=[str(f) for f in files])
        for f in files:
            text = read_text(f)
            lines = text.splitlines()
            lines_nc = [LINE_COMMENT_RE.sub("", ln) for ln in lines]
            text_nc = "\n".join(lines_nc)

            if st.title is None:
                m = TITLE_RE.search(text_nc)
                if m:
                    st.title = clean_tex_text(m.group(1))
                    for idx, raw in enumerate(lines, start=1):
                        if TITLE_CMD_RE.search(LINE_COMMENT_RE.sub("", raw)):
                            st.title_file = str(f)
                            st.title_line = idx
                            break

            if st.author is None:
                m = AUTHOR_RE.search(text_nc)
                if m:
                    st.author = clean_tex_text(m.group(1))

            if st.abstract is None:
                m = ABSTRACT_BLOCK_RE.search(text_nc)
                if m:
                    first_line = m.group(1).strip().splitlines()[:1]
                    st.abstract = clean_tex_text(first_line[0]) if first_line else ""
                    begin_line = None
                    for idx, raw in enumerate(lines, start=1):
                        if ABSTRACT_BEGIN_RE.search(LINE_COMMENT_RE.sub("", raw)):
                            begin_line = idx
                            break
                    st.abstract_file = str(f)
                    st.abstract_line = begin_line
            # Detect a thebibliography environment and treat it as a "References" section.
            # We add the first occurrence per file.
            # Detect \begin{thebibliography}{...} anywhere in this file
            for i, ln in enumerate(lines_nc, start=1):
               if not st.bib_section:
                  if BIB_BEGIN_RE.search(ln):
                     # Append a single "References" section for the whole project (first hit wins)
                     st.sections.append(Node(title="References", file=str(f), line=i))
                     st.bib_section = True   # mark globally

            for i, _raw in enumerate(lines, start=1):
                ln = lines_nc[i-1]
                for m in TOP_SECTION_RE.finditer(ln):
                    st.sections.append(Node(title=clean_tex_text(m.group(1)), file=str(f), line=i))

        # ----- Enforce appearance order and push references to the end -----
        file_pos = {str(f): idx for idx, f in enumerate(files)}
        try:
            st.sections.sort(key=lambda n: (file_pos.get(n.file, 10**9), n.line))
        except Exception:
            pass

        def _strip_tags(t: str) -> str:
            return re.sub(r'<[^>]*>', '', t or '')
        def _is_refs(title: str) -> bool:
            tt = _strip_tags(title).strip()
            return re.fullmatch(r'(?:references?|bibliography)', tt, flags=re.IGNORECASE) is not None
        others = [s for s in st.sections if not _is_refs(s.title)]
        refs = [s for s in st.sections if _is_refs(s.title)]
        st.sections = others + refs

        return st

    # ---------------- Session selection & parsing ----------------

    @app.post('/api/select-main')
    def api_select_main():
        data = request.get_json(force=True)
        raw_main_path = data.get('main_path', '')
        try:
            main_path = coerce_existing_file_or_error(raw_main_path)
        except ValueError as e:
            return jsonify({'error': str(e)}), 404
        if main_path.suffix.lower() != '.tex':
            return jsonify({'error': 'must select a .tex file'}), 400
        state.main_tex = main_path.resolve()
        state.project_root = state.main_tex.parent
        print("Selected main:", state.main_tex, "project_root:", state.project_root, flush=True)
        return jsonify({'ok': True, 'project_root': str(state.project_root), 'main': str(state.main_tex)})

    @app.post('/api/parse')
    def api_parse():
        try:
            data = request.get_json(force=True)
            raw_path = data.get('main_path', '')
            if raw_path:
                try:
                    main_path = coerce_existing_file_or_error(raw_path)
                except ValueError as e:
                    if state.main_tex and state.main_tex.exists():
                        main_path = state.main_tex
                    else:
                        return jsonify({'error': str(e)}), 404
                state.main_tex = main_path.resolve()
                state.project_root = state.main_tex.parent
            else:
                _, _ = tex_project_sanity()

            st = parse_structure(state.main_tex)
            payload = {
                'title': st.title,
                'title_file': st.title_file,
                'title_line': st.title_line,
                'author': st.author,
                'abstract': st.abstract,
                'abstract_file': st.abstract_file,
                'abstract_line': st.abstract_line,
                'sections': [n.__dict__ for n in st.sections],
                'files': st.files,
                'main': str(state.main_tex),
            }
            return jsonify(payload)
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    # ---------------- Block finders & editors ----------------

    SECTION_CMD_RE = TOP_SECTION_RE

    def find_section_block(file_path: Path, start_line: int) -> Tuple[int, int, str]:
        text = read_text(file_path)
        lines = text.splitlines()
        lines_nc = [LINE_COMMENT_RE.sub("", ln) for ln in lines]

        idx = start_line - 1
        if idx < 0 or idx >= len(lines_nc):
            raise ValueError('start_line out of range')

        # --- Try to align to a \section at/near start_line (current behavior) ---
        sec_idx = None
        for j in range(idx, min(idx + 3, len(lines_nc))):
            if SECTION_CMD_RE.search(lines_nc[j]):
                sec_idx = j
                break
        if sec_idx is not None:
            end = len(lines_nc)
            for k in range(sec_idx + 1, len(lines_nc)):
                if SECTION_CMD_RE.search(lines_nc[k]):
                    end = k
                    break
            block = "\n".join(lines[sec_idx:end])
            return (sec_idx + 1, end, block)

        # --- NEW: try a thebibliography environment at/near start_line ---
        bib_idx = None
        for j in range(idx, min(idx + 3, len(lines_nc))):
            if BIB_BEGIN_RE.search(lines_nc[j]):
                bib_idx = j
                break
        if bib_idx is not None:
            end = None
            for k in range(bib_idx + 1, len(lines_nc)):
                if BIB_END_RE.search(lines_nc[k]):
                    end = k + 1  # exclusive; include \end{thebibliography} line
                    break
            if end is None:
                raise ValueError('No \\end{thebibliography} found after \\begin{thebibliography}.')
            block = "\n".join(lines[bib_idx:end])
            return (bib_idx + 1, end, block)

        # Neither a \section nor a thebibliography block was found nearby.
        raise ValueError('No \\section or thebibliography block at/near start_line')

    def find_abstract_block(file_path: Path) -> Tuple[int, int, str]:
        text = read_text(file_path)
        lines = text.splitlines()
        lines_nc = [LINE_COMMENT_RE.sub("", ln) for ln in lines]
        start_idx = None
        for i, ln in enumerate(lines_nc):
            if ABSTRACT_BEGIN_RE.search(ln):
                start_idx = i
                break
        if start_idx is None:
            raise ValueError('No \\begin{abstract} found in file.')
        end_idx = None
        for j in range(start_idx+1, len(lines_nc)):
            if ABSTRACT_END_RE.search(lines_nc[j]):
                end_idx = j + 1  # end as first line AFTER the block
                break
        if end_idx is None:
            raise ValueError('No \\end{abstract} found after \\begin{abstract}.')
        block = "\n".join(lines[start_idx:end_idx])
        return (start_idx+1, end_idx, block)

    TITLE_BLOCK_RE = re.compile(r"(\\title\s*\{)(.*?)(\})", re.DOTALL)

    def replace_title_block(file_path: Path, new_title: str) -> None:
        root, _ = tex_project_sanity()
        text = read_text(file_path)
        m = TITLE_BLOCK_RE.search(text)
        if not m:
            raise ValueError("Could not locate \\title{...} in the specified file.")
        newline = detect_newline_style(text)
        # backup
        backup_dir = root / 'backup'
        backup_dir.mkdir(parents=True, exist_ok=True)
        base = file_path.name
        n = 1
        while (backup_dir / f"{base}.{n}").exists():
            n += 1
        with open(backup_dir / f"{base}.{n}", 'w', encoding='utf-8', newline='') as bf:
            bf.write(text)
        # Replace only the inner content (group 2)
        new_text = text[:m.start(2)] + new_title + text[m.end(2):]
        with open(file_path, 'w', encoding='utf-8', newline='') as wf:
            wf.write(new_text.replace("\n", newline))

    # ------- REST: section, abstract, title -------

    @app.get('/api/section')
    def api_get_section():
        file_path = Path(request.args.get('file', ''))
        start_line = int(request.args.get('start_line', '1'))
        try:
            _, _ = tex_project_sanity()
            file_path = safe_under_project(file_path)
            s, e, blk = find_section_block(file_path, start_line)
            return jsonify({'file': str(file_path), 'start_line': s, 'end_line': e, 'content': blk})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    @app.post('/api/section_save')
    def api_section_save():
        data = request.get_json(force=True)
        file_path = Path(data.get('file', ''))
        start_line = int(data.get('start_line', 1))
        end_line = int(data.get('end_line', 1))
        new_content = data.get('content', '')
        try:
            root, _ = tex_project_sanity()
            file_path = safe_under_project(file_path)
            text = read_text(file_path)
            newline = detect_newline_style(text)
            lines = text.splitlines()
            if not (1 <= start_line <= end_line <= len(lines)):
                raise ValueError(f'invalid start/end range: {start_line}-{end_line} for file with {len(lines)} lines')

            # backup
            backup_dir = root / 'backup'
            backup_dir.mkdir(parents=True, exist_ok=True)
            base = file_path.name
            n = 1
            while (backup_dir / f"{base}.{n}").exists():
                n += 1
            with open(backup_dir / f"{base}.{n}", 'w', encoding='utf-8', newline='') as bf:
                bf.write(text)

            new_lines = new_content.splitlines()
            updated = lines[:start_line-1] + new_lines + lines[end_line:]
            with open(file_path, 'w', encoding='utf-8', newline='') as wf:
                wf.write(newline.join(updated))
            return jsonify({'ok': True, 'backup': str(backup_dir / f"{base}.{n}"), 'version': n})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    @app.get('/api/abstract')
    def api_get_abstract():
        file_path = Path(request.args.get('file', ''))
        try:
            _, _ = tex_project_sanity()
            file_path = safe_under_project(file_path)
            s, e, blk = find_abstract_block(file_path)
            return jsonify({'file': str(file_path), 'start_line': s, 'end_line': e, 'content': blk})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    @app.post('/api/abstract_save')
    def api_abstract_save():
        data = request.get_json(force=True)
        file_path = Path(data.get('file', ''))
        start_line = int(data.get('start_line', 1))
        end_line = int(data.get('end_line', 1))
        new_content = data.get('content', '')
        try:
            root, _ = tex_project_sanity()
            file_path = safe_under_project(file_path)
            text = read_text(file_path)
            newline = detect_newline_style(text)
            lines = text.splitlines()
            if not (1 <= start_line <= end_line <= len(lines)):
                raise ValueError(f'invalid start/end range: {start_line}-{end_line} for file with {len(lines)} lines')

            backup_dir = root / 'backup'
            backup_dir.mkdir(parents=True, exist_ok=True)
            base = file_path.name
            n = 1
            while (backup_dir / f"{base}.{n}").exists():
                n += 1
            with open(backup_dir / f"{base}.{n}", 'w', encoding='utf-8', newline='') as bf:
                bf.write(text)

            new_lines = new_content.splitlines()
            updated = lines[:start_line-1] + new_lines + lines[end_line:]
            with open(file_path, 'w', encoding='utf-8', newline='') as wf:
                wf.write(newline.join(updated))
            return jsonify({'ok': True, 'backup': str(backup_dir / f"{base}.{n}"), 'version': n})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    @app.get('/api/title_info')
    def api_title_info():
        try:
            _, main_tex = tex_project_sanity()
            st = parse_structure(main_tex)
            return jsonify({
                'title': st.title,
                'title_file': st.title_file,
                'title_line': st.title_line
            })
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    @app.post('/api/title_save')
    def api_title_save():
        data = request.get_json(force=True)
        file_path = Path(data.get('file', ''))
        new_title = data.get('new_title', '')
        try:
            _, _ = tex_project_sanity()
            file_path = safe_under_project(file_path)
            replace_title_block(file_path, new_title)
            return jsonify({'ok': True})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

    # ---------------- Config & Compile (local engine) ----------------

    @app.get('/api/config/latex')
    def api_get_latex_config():
        return jsonify({'engine_path': state.latex_engine_path})

    @app.post('/api/config/latex')
    def api_set_latex_config():
        data = request.get_json(force=True)
        p = data.get('engine_path', '').strip()
        if not p:
            return jsonify({'error': 'engine_path required'}), 400
        exe = Path(p)
        if not exe.exists() or not exe.is_file():
            return jsonify({'error': f'engine not found: {p}'}), 404
        if os.name != 'nt' and not os.access(exe, os.X_OK):
            return jsonify({'error': f'not executable: {p}'}), 400
        state.latex_engine_path = p  # keep EXACT path string
        return jsonify({'ok': True, 'engine_path': state.latex_engine_path})

    def run_engine(engine_path: str, project_root: Path, main_tex: Path) -> Tuple[bool, str, Optional[Path]]:
        # Choose command based on selected engine
        engine_basename = os.path.basename(engine_path).lower()

        if engine_basename == "latexmk" or engine_basename.endswith(os.sep + "latexmk"):
        # Use latexmk to drive PDF output explicitly
        # (you can switch to "-xelatex" or "-lualatex" if desired)
            cmd = [engine_path, "-pdf", "-interaction=nonstopmode", "-halt-on-error", str(main_tex.name)]
        else:
        # Direct engine (pdflatex/xelatex/lualatex)
            cmd = [engine_path, "-interaction=nonstopmode", "-halt-on-error", str(main_tex.name)]

        print("RUN:", cmd, "cwd:", project_root, flush=True)
        try:
            proc = subprocess.run(
                cmd, cwd=str(project_root),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
            log = proc.stdout
        except FileNotFoundError as e:
            return False, f"Engine not found or not executable: {engine_path}\n{e}", None
        except PermissionError as e:
            return False, f"Permission error running engine: {engine_path}\n{e}", None

        pdf = project_root / (main_tex.stem + ".pdf")
        ok = (proc.returncode == 0) and pdf.exists()
        if not ok and not pdf.exists():
            log += "\n[ERR] Expected PDF not found: " + str(pdf)
        return ok, log, (pdf if ok else None)

    @app.post('/api/compile')
    def api_compile():
        try:
            project_root, main_tex = tex_project_sanity()
            if not state.latex_engine_path:
                return jsonify({'ok': False, 'log': 'LaTeX engine not configured. Right-click PDF to set pdflatex/xelatex path.'}), 200
            ok, log, pdf = run_engine(state.latex_engine_path, project_root, main_tex)
            if not ok:
                return jsonify({'ok': False, 'log': log}), 200
            return jsonify({'ok': True, 'log': log, 'pdf_url': f"/pdf?path={pdf}"}), 200
        except Exception as e:
            return jsonify({'ok': False, 'log': str(e)}), 400

    @app.get('/pdf')
    def pdf():
        try:
            path = Path(request.args.get("path", ""))
            if not path:
                return "path required", 400
            rp = safe_under_project(path)
            if not rp.exists() or rp.suffix.lower() != ".pdf":
                return "pdf not found", 404
            return send_file(str(rp), mimetype="application/pdf", as_attachment=False, download_name=rp.name)
        except Exception as e:
            return f"error: {e}", 400

    # ---------------- Frontend ----------------

    @app.get('/')
    def index():
        return Response(FRONTEND_INDEX_HTML, mimetype='text/html')

    return app


# ---------------------------
# Frontend (HTML + CSS + JS)
# ---------------------------

FRONTEND_INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>LaTeX Project — ToC & Editor</title>
  <style>
    :root { --bg:#0f172a; --panel:#0b1220; --line:#1f2937; --muted:#94a3b8; --text:#e5e7eb; --accent:#22d3ee; --warn:#f59e0b; --err:#ef4444; }
    * { box-sizing: border-box; }
    body { margin:0; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto; background:var(--bg); color:var(--text); }
    header { padding: 12px 14px; border-bottom:1px solid var(--line); display:flex; gap:12px; align-items:center; }
    button { background:#111827; border:1px solid #334155; color:#e2e8f0; padding:8px 12px; border-radius:8px; cursor:pointer; }
    button:disabled { opacity:.5; cursor:not-allowed; }
    .fn { font-size:14px; }
    .right { margin-left:auto; color:#94a3b8; font-size:12px; }
    .panel { padding: 12px; }
    .card { border:1px solid var(--line); border-radius:12px; overflow:hidden; margin-bottom:12px; }
    .card h3 { margin:0; padding:10px 12px; border-bottom:1px solid var(--line); background:#101827; font-size:14px; }
    .card .content { padding: 10px 12px; font-size:14px; }
    .row { display:flex; gap:8px; align-items:center; padding:6px 0; flex-wrap: wrap; }
    .label { color:#93c5fd; width:120px; }
    .error { border-left:4px solid var(--err); background:#1b0f13; color:#fecaca; padding:10px 12px; margin:12px 0; border:1px solid #7f1d1d; border-radius:12px; }
    .section { padding:8px 10px; border-top:1px dashed var(--line); cursor:pointer; display:flex; gap:8px; }
    .section:hover { background:#0a1326; }
    .sec-file { color:#a7f3d0; font-size:12px; margin-left:auto; }

    /* Inline edit controls */
    .tiny-btn { background:#0f172a; border:1px solid #334155; color:#cbd5e1; padding:2px 6px; border-radius:6px; font-size:12px; cursor:pointer; }
    .tiny-btn:hover { background:#0a1326; }
    input[type="text"].inline { width:100%; background:#0a1326; color:#e5e7eb; border:1px solid #334155; border-radius:6px; padding:6px 8px; }
    .title-edit { display:flex; align-items:center; gap:8px; flex:1 1 auto; min-width: 300px; }
    .title-edit .actions { display:flex; gap:6px; flex:0 0 auto; }
    .title-edit .hint { white-space:nowrap; color:#94a3b8; }

    /* Modal basics */
    .mask { position:fixed; inset:0; background:rgba(0,0,0,.6); display:none; align-items:center; justify-content:center; z-index: 9999; }
    .modal { width:min(1100px,92vw); height:min(720px,88vh); background:#0b1220; border:1px solid var(--line); border-radius:14px; display:flex; flex-direction:column; overflow:hidden; }
    .mbar { padding:10px; border-bottom:1px solid var(--line); display:flex; gap:8px; align-items:center; }
    .mpath { margin-left:auto; color:#94a3b8; font-size:12px; }
    textarea { flex:1; width:100%; border:none; outline:none; background:#050a18; color:#e5e7eb; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:13px; padding:12px; }

    /* PDF modal */
    #pdfFrame { width:100%; height:70vh; border:none; }
    .log { white-space: pre-wrap; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:12px; background:#050a18; color:#e5e7eb; padding:10px; border-radius:8px; border:1px solid #1f2937; max-height: 40vh; overflow:auto; }

    /* Picker modal — scrollable lists */
    .picker { display:flex; gap:12px; padding:10px; flex:1; overflow:hidden; }
    .picker .col { flex:1; border:1px solid var(--line); border-radius:10px; display:flex; flex-direction:column; min-height:0; }
    .picker .col .item.hint { flex:0 0 auto; }
    #roots, #dirList { flex:1 1 auto; overflow:auto; min-height:0; }
    .item { padding:6px 8px; border-bottom:1px solid #0f1a33; cursor:pointer; display:flex; justify-content:space-between; }
    .item:hover { background:#0a1326; }
    .hint { color:#94a3b8; font-size:12px; }

    /* Abstract file link same color as sections */
    a.filelink { color:#a7f3d0 !important; text-decoration:none; }
    a.filelink:hover { text-decoration:underline; }

    /* Error overlay */
    #errOverlay { position: fixed; right: 10px; bottom: 10px; background:#1b0f13; color:#fecaca; border:1px solid #7f1d1d; border-radius:10px; padding:10px 12px; max-width: 60vw; display:none; z-index: 10000; font-family: ui-monospace, monospace; font-size:12px; }
  </style>
</head>
<body>
  <header id="topbar">
    <button id="btnFile" class="fn" title="Left click / Right click: choose main.tex (Windows roots only)">File</button>
    <button id="btnToc" class="fn" title="Left click: generate ToC" disabled>ToC</button>
    <button id="btnPdf" class="fn" title="Left click: compile PDF; Right click: choose engine (POSIX auto-detect)">PDF</button>
    <div class="right" id="status">No file selected</div>
  </header>

  <div class="panel" id="panel">
    <div class="card"><h3>Welcome</h3><div class="content">
       Use <strong>File</strong> to choose your <code>main.tex</code>.<br>
       Click <strong>ToC</strong> to parse the article structure.<br>
       Right-click <strong>PDF</strong> on POSIX/WSL to auto-detect <code>pdflatex</code>/<code>xelatex</code> and pick one; on Windows you can browse to the *.exe.
    </div></div>
  </div>
   
  <!-- Edit Modal -->
  <div id="editMask" class="mask">
    <div class="modal">
      <div class="mbar">
        <strong id="editTitle">Edit Block</strong>
        <span class="mpath" id="editPath"></span>
        <button id="btnSelectAll" title="Select all text (then Ctrl+C)">Select all</button>
        <button id="btnSaveSec">Save</button>
        <button id="btnCloseSec">Close</button>
      </div>
      <textarea id="secEditor" spellcheck="false"></textarea>
    </div>
  </div>

  <!-- PDF Modal -->
  <div id="pdfMask" class="mask">
    <div class="modal">
      <div class="mbar">
        <strong>PDF Preview</strong>
        <button id="btnClosePdf">Close</button>
      </div>
      <iframe id="pdfFrame"></iframe>
      <details style="margin:10px;">
        <summary>Build log</summary>
        <div id="pdfLog" class="log"></div>
      </details>
    </div>
  </div>

  <!-- Picker Modal (reused for file, engine browse, and detected engine list) -->
  <div id="pickMask" class="mask">
    <div class="modal">
      <div class="mbar">
        <strong id="pickTitle">Choose</strong>
        <span class="mpath hint" id="pickHint"></span>
        <button id="btnPickOk" disabled>Select</button>
        <button id="btnPickClose">Close</button>
      </div>
      <div class="picker">
        <div class="col">
          <div class="item hint"><span>Roots / Sources</span><span></span></div>
          <div id="roots"></div>
        </div>
        <div class="col">
          <div class="item hint"><span>Items</span><span id="curDir"></span></div>
          <div id="dirList"></div>
        </div>
      </div>
    </div>
  </div>

  <div id="errOverlay"></div>

<script>
  (function(){
    const panel = document.getElementById('panel');
    const statusEl = document.getElementById('status');
    const btnFile = document.getElementById('btnFile');
    const btnToc = document.getElementById('btnToc');
    const btnPdf = document.getElementById('btnPdf');

    // Edit modal
    const editMask = document.getElementById('editMask');
    const editTitle = document.getElementById('editTitle');
    const editPath = document.getElementById('editPath');
    const secEditor = document.getElementById('secEditor');
    const btnSaveSec = document.getElementById('btnSaveSec');
    const btnCloseSec = document.getElementById('btnCloseSec');
    const btnSelectAll = document.getElementById('btnSelectAll');

    // PDF modal
    const pdfMask = document.getElementById('pdfMask');
    const pdfFrame = document.getElementById('pdfFrame');
    const pdfLog = document.getElementById('pdfLog');
    const btnClosePdf = document.getElementById('btnClosePdf');

    // Picker modal
    const pickMask = document.getElementById('pickMask');
    const pickTitle = document.getElementById('pickTitle');
    const pickHint = document.getElementById('pickHint');
    const btnPickOk = document.getElementById('btnPickOk');
    const btnPickClose = document.getElementById('btnPickClose');
    const rootsEl = document.getElementById('roots');
    const dirListEl = document.getElementById('dirList');
    const curDirEl = document.getElementById('curDir');

    // Error overlay
    const errOverlay = document.getElementById('errOverlay');
    function showOverlayErr(msg){
      errOverlay.textContent = String(msg);
      errOverlay.style.display = 'block';
      setTimeout(()=>{ errOverlay.style.display = 'none'; }, 6000);
    }
    window.addEventListener('error', function(e){
      showOverlayErr(e.message || e);
    });

    // Picker state
    var pickerMode = 'tex'; // 'tex' | 'engine' | 'engine-list'
    var pickedPath = null;

    // Session state
    var selectedMain = null;
    var currentSection = null;

    // Extra state for Title/Abstract quick access
    var currentTitleInfo = null; // {title, title_file, title_line}
    var currentAbstractInfo = null; // {file, line, mainPath}

    async function api(path, opts){
      const r = await fetch(path + (path.includes('?') ? '' : ''), opts);
      let data = null;
      try { data = await r.json(); } catch(e) { throw new Error('Invalid JSON from ' + path); }
      if (!r.ok || (data && data.error)) {
        const msg = (data && data.error) ? data.error : ('HTTP ' + r.status);
        throw new Error(msg);
      }
      return data;
    }

    function esc(s){ return s==null?'' : s; }

    function showError(message){
      panel.innerHTML = `<div class="error"><strong>Error:</strong> ${message}</div>`;
    }

    // ---------------- Picker (modal) ----------------

    async function openPicker(mode, title, hint){
      pickerMode = mode;
      pickTitle.textContent = title;
      pickHint.textContent = hint || '';
      btnPickOk.disabled = true;
      pickedPath = null;
      rootsEl.innerHTML = '';
      dirListEl.innerHTML = '';
      curDirEl.textContent = '';
      pickMask.style.display = 'flex';
      try {
        const d = await api('/api/roots?mode=' + encodeURIComponent(mode));
        for (const root of d.roots){
          const row = document.createElement('div'); row.className = 'item';
          row.innerHTML = `<span>${root.label}</span><span>dir</span>`;
          row.addEventListener('click', () => { loadDir(root.path, mode); });
          rootsEl.appendChild(row);
        }
        if (mode === 'engine-list') {
          // dirList will be filled by caller with candidates; roots may stay empty
        }
      } catch (e) {
        dirListEl.innerHTML = `<div class="item hint">Failed to load roots: ${esc(e.message || e)}</div>`;
        showOverlayErr(e.message || e);
      }
    }

    async function loadDir(path, mode){
      curDirEl.textContent = path;
      dirListEl.innerHTML = '';
      try {
        const d = await api('/api/list?path=' + encodeURIComponent(path) + '&mode=' + (mode || pickerMode));
        if (!d.items || d.items.length === 0){
          dirListEl.innerHTML = `<div class="item hint"><span>(empty)</span><span></span></div>`;
          return;
        }
        for (const it of d.items){
          const row = document.createElement('div'); row.className = 'item';
          row.innerHTML = `<span>${it.label || it.path}</span><span>${it.is_dir ? 'dir' : (pickerMode==='engine'?'bin':'tex')}</span>`;
          row.addEventListener('click', async () => {
            if (it.is_dir){
              await loadDir(it.path, mode);
            } else {
              pickedPath = it.path;
              btnPickOk.disabled = false;
              for (const el of dirListEl.children) el.style.background = '';
              row.style.background = '#0a1326';
            }
          });
          dirListEl.appendChild(row);
        }
        dirListEl.scrollTop = 0;
      } catch (e) {
        dirListEl.innerHTML = `<div class="item hint"><span>Error</span><span>${esc(e.message || e)}</span></div>`;
        showOverlayErr(e.message || e);
      }
    }

    btnPickClose.addEventListener('click', () => { pickMask.style.display = 'none'; });

    btnPickOk.addEventListener('click', async () => {
      if (!pickedPath) return;
      pickMask.style.display = 'none';
      try {
        if (pickerMode === 'tex'){
          await selectMain(pickedPath);
        } else {
          await setEngine(pickedPath);
        }
      } catch (e) {
        alert('Selection failed: ' + (e.message || e));
      }
    });

    // ---------------- Top bar actions ----------------

    // File: left OR right click behave the same
    async function openFilePicker(){
      try{
        await openPicker('tex', 'Choose main.tex (Windows roots only)', 'Navigate and select your LaTeX entry file.');
      }catch(e){
        // Fallback: prompt for a path to main.tex
        showOverlayErr(e.message || e);
        const p = window.prompt('Enter full path to main.tex:');
        if (p) {
          try { await selectMain(p); } catch(err){ showError(err.message || err); }
        }
      }
    }
    btnFile.addEventListener('click', openFilePicker);
    btnFile.addEventListener('contextmenu', function(e){ e.preventDefault(); openFilePicker(); });

    btnToc.addEventListener('click', async () => {
      try { await refreshToc(); } catch(e){ showError(e.message || e); }
    });

    // Left click = compile + open popup
    btnPdf.addEventListener('click', async () => {
      try{
        const d = await api('/api/compile', {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body: JSON.stringify({})
        });

        pdfLog.textContent = d.log || '';
        if (d.ok && d.pdf_url){
          pdfFrame.src = d.pdf_url + '&_=' + Date.now();
        } else {
          pdfFrame.src = 'about:blank';
        }
        pdfMask.style.display = 'flex';
      } catch (e) {
        pdfLog.textContent = (e.message || String(e));
        pdfFrame.src = 'about:blank';
        pdfMask.style.display = 'flex';
      }
    });

    // Right click = (POSIX) detect engines via `which` and list, else browse
    btnPdf.addEventListener('contextmenu', async (e) => {
      e.preventDefault();
      try{
        const d = await api('/api/engines/detect');
        if (d.posix && d.candidates && d.candidates.length > 0){
          await openPicker('engine-list', 'Choose LaTeX engine', 'Auto-detected via `which`');
          // Fill candidate list in dirList
          const dirListEl = document.getElementById('dirList');
          dirListEl.innerHTML = '';
          for (const path of d.candidates){
            const row = document.createElement('div'); row.className = 'item';
            row.innerHTML = `<span>${path}</span><span>bin</span>`;
            row.addEventListener('click', () => {
              pickedPath = path;
              for (const el of dirListEl.children) el.style.background = '';
              row.style.background = '#0a1326';
              document.getElementById('btnPickOk').disabled = false;
            });
            dirListEl.appendChild(row);
          }
          document.getElementById('curDir').textContent = 'Detected engines';
        } else {
          // Fallback to browse
          await openPicker('engine', 'Choose LaTeX engine', (d.posix ? 'Browse /usr/local/bin or /usr/bin' : 'Browse to your LaTeX .exe'));
        }
      }catch(err){
        showError(err.message || err);
      }
    });

    btnClosePdf.addEventListener('click', () => {
      pdfMask.style.display = 'none';
      pdfFrame.src = 'about:blank';
    });

    async function selectMain(mainPath){
      const res = await api('/api/select-main', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({main_path: mainPath})});
      selectedMain = res.main;
      statusEl.textContent = 'File: ' + selectedMain + (engineStatus() ? ' • ' + engineStatus() : '');
      btnToc.disabled = false;
      btnPdf.disabled = false;
      await refreshToc();
    }

    function engineStatus(){
      const el = document.querySelector('[data-engine-path]');
      return el ? ('Engine: ' + el.getAttribute('data-engine-path')) : '';
    }

    async function setEngine(enginePath){
      const d = await api('/api/config/latex', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({engine_path: enginePath})});
      const spanId = 'enginePathSpan';
      let holder = document.getElementById(spanId);
      if (!holder){
        holder = document.createElement('span');
        holder.id = spanId;
        document.body.appendChild(holder);
      }
      holder.setAttribute('data-engine-path', d.engine_path || '');
      statusEl.textContent = (selectedMain ? ('File: ' + selectedMain + ' • ') : '') + 'Engine: ' + (d.engine_path || '(unset)');
    }

    // ---------------- ToC rendering (with Title/Abstract controls) ----------------

    async function refreshToc(){
      if (!selectedMain) throw new Error('Select main.tex first.');
      const data = await api('/api/parse', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({main_path: selectedMain})});
      const mainPath = data.main;

      currentTitleInfo = { title: data.title, title_file: data.title_file, title_line: data.title_line };
      currentAbstractInfo = { file: data.abstract_file, line: data.abstract_line, mainPath: mainPath };

      const parts = [];
      parts.push(`<div class="card"><h3>Overview</h3><div class="content">`);

      // Title with inline edit icon
      const titleDisp = esc(data.title)||'(untitled)';
      const titleLoc = data.title_file ? (data.title_file === mainPath ? ' (main.tex' + (data.title_line? (':'+data.title_line):'') + ')' : ' (' + data.title_file.split(/[\\/]/).pop() + ')') : '';
      parts.push(`
        <div class="row" id="titleRow">
          <div class="label">Title:</div>
          <div id="titleView" class="title-edit">
            <span id="titleText" style="flex:1 1 auto;">${titleDisp}</span>
            <span class="hint">${esc(titleLoc)}</span>
            <div class="actions">
              <button class="tiny-btn" id="btnEditTitle" title="Edit title">✏️</button>
            </div>
          </div>
        </div>
      `);

      // Author
      parts.push(`<div class="row"><div class="label">Author:</div><div>${esc(data.author)||'Unknown'}</div></div>`);

      // Abstract — one-line + location (clickable)
      if (data.abstract){
        var locHtml = '';
        if (data.abstract_file){
          if (data.abstract_file === mainPath && data.abstract_line){
            locHtml = `<a href="#" id="absLink" class="filelink">main.tex:${data.abstract_line}</a>`;
          } else {
            const bn = data.abstract_file.split(/[\\/]/).pop();
            locHtml = `<a href="#" id="absLink" class="filelink">${bn}</a>`;
          }
        }
        parts.push(`<div class="row"><div class="label">Abstract:</div><div>${esc(data.abstract)} <span class="hint">[${locHtml}]</span></div></div>`);
      } else {
        parts.push(`<div class="row"><div class="label">Abstract:</div><div class="hint">(none)</div></div>`);
      }

      parts.push(`</div></div>`);

      // Sections
      parts.push(`<div class="card"><h3>Sections (top-level)</h3><div class="content" id="secList"></div></div>`);
      panel.innerHTML = parts.join('');

      // Wire up Title inline edit
      const btnEditTitle = document.getElementById('btnEditTitle');
      if (btnEditTitle) btnEditTitle.addEventListener('click', enterTitleEdit);

      // Wire up Abstract link
      const absLink = document.getElementById('absLink');
      if (absLink && data.abstract_file){
        absLink.addEventListener('click', async (e) => {
          e.preventDefault();
          await openAbstractEditor(data.abstract_file);
        });
      }

      // Render Sections
      const secList = document.getElementById('secList');
      for (const s of data.sections){
        const bn = (s.file === mainPath) ? 'main.tex' : (s.file.split(/[\\/]/).pop());
        const tail = (s.file === mainPath) ? ` (${bn}:${s.line})` : ` (${bn})`;
        const row = document.createElement('div'); row.className = 'section';
        row.innerHTML = `<div>${s.title}</div><div class="sec-file">${tail}</div>`;
        row.addEventListener('click', () => openSectionEditor(s));
        secList.appendChild(row);
      }

      if (data.sections.length === 0) {
        const warn = document.createElement('div');
        warn.className = 'error';
        warn.style.borderLeftColor = '#f59e0b';
        warn.style.background = '#1b1610';
        warn.style.color = '#fde68a';
        warn.textContent = 'No top-level \\section found (they might be macro-wrapped or only subsections).';
        secList.parentElement.appendChild(warn);
      }
    }

    // -------- Title inline editor (wide input) --------

    function enterTitleEdit(){
      const row = document.getElementById('titleRow');
      const cur = (currentTitleInfo && currentTitleInfo.title) ? currentTitleInfo.title : '';
      const file = (currentTitleInfo && currentTitleInfo.title_file) ? currentTitleInfo.title_file : '';
      const locHint = ((currentTitleInfo && currentTitleInfo.title_line) && file) ? (file.endsWith('main.tex') ? `main.tex:${currentTitleInfo.title_line}` : file) : (file || '');

      row.innerHTML = `
        <div class="label">Title:</div>
        <div id="titleEdit" class="title-edit">
          <input type="text" id="titleInput" class="inline" />
          <span class="hint">${esc(locHint)}</span>
          <div class="actions">
            <button class="tiny-btn" id="btnSaveTitle">Save</button>
            <button class="tiny-btn" id="btnCancelTitle">Cancel</button>
          </div>
        </div>
      `;
      // Set value programmatically
      const inputEl = document.getElementById('titleInput');
      if (inputEl) { inputEl.value = cur; inputEl.focus(); inputEl.select(); }

      document.getElementById('btnSaveTitle').addEventListener('click', saveTitleEdit);
      document.getElementById('btnCancelTitle').addEventListener('click', refreshToc);
    }

    async function saveTitleEdit(){
      const input = document.getElementById('titleInput');
      const newTitle = input ? input.value : '';
      const file = (currentTitleInfo && currentTitleInfo.title_file) ? currentTitleInfo.title_file : null;
      if (!file) { alert('Cannot locate \\\\title source file.'); return; }
      await api('/api/title_save', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({file, new_title: newTitle}) });
      await refreshToc();
    }

    // -------- Abstract editor --------

    async function openAbstractEditor(filePath){
      const d = await api(`/api/abstract?file=${encodeURIComponent(filePath)}`);
      currentSection = {file: d.file, start_line: d.start_line, end_line: d.end_line, isAbstract: true};
      secEditor.value = d.content;
      editTitle.textContent = `Edit: Abstract`;
      editPath.textContent = `${d.file}:${d.start_line}-${d.end_line}`;
      editMask.style.display = 'flex';
    }

    // -------- Section editor --------

    async function openSectionEditor(s){
      const d = await api(`/api/section?file=${encodeURIComponent(s.file)}&start_line=${s.line}`);
      currentSection = {file: d.file, start_line: d.start_line, end_line: d.end_line, isAbstract: false};
      secEditor.value = d.content;
      editTitle.textContent = `Edit: ${s.title}`;
      editPath.textContent = `${d.file}:${d.start_line}-${d.end_line}`;
      editMask.style.display = 'flex';
    }

    btnCloseSec.addEventListener('click', () => { editMask.style.display = 'none'; });

    btnSelectAll.addEventListener('click', () => {
      secEditor.focus();
      secEditor.select();
    });

    btnSaveSec.addEventListener('click', async () => {
      if (!currentSection) return;
      const payload = {file: currentSection.file, start_line: currentSection.start_line, end_line: currentSection.end_line, content: secEditor.value};
      const url = currentSection.isAbstract ? '/api/abstract_save' : '/api/section_save';
      await api(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
      alert("Saved. A backup copy was created under the project's backup/ folder.");
      editMask.style.display = 'none';
      await refreshToc();
    });
  })();
</script>
</body>
</html>
"""

# ---------------------------
# Entrypoint
# ---------------------------

def main():
    parser = argparse.ArgumentParser(description='LaTeX Project Browser/Editor — v3.12')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=5000)
    args = parser.parse_args()

    app = create_app()
    app.config['JSON_AS_ASCII'] = False
    app.run(host=args.host, port=args.port, debug=True)


if __name__ == '__main__':
    main()
