#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (c) 2026 Payton Smyth (https://paytonsmyth.com) | SPDX-License-Identifier: MS-RL (full text at bottom)
"""
Python Smyth AI agent for Linux — autonomous mode, API via requests (no openai SDK)
"""
import os

# ===== SETTINGS =====
API_BASE = ""  # Set your OpenAI-compatible API endpoint
API_KEY = os.environ.get("PAYTON_API_KEY", "")  # Set key or PAYTON_API_KEY env var
MODEL = ""     # Set your model name
MAX_HISTORY = 300          # messages kept in memory
MAX_STEPS = 20            # max autonomous steps per task
MAX_OUTPUT_CHARS = 4000   # truncate long command output
CMD_TIMEOUT = 45          # single command timeout, sec
SAFETY_FILTER = True      # block obviously destructive commands
CONFIRM_EACH_CMD = False   # ask confirmation [y/N] before each command
MEMORY_ENABLED = True     # persistent memory in paytonsmyth_memory.md (0 extra API requests)
MEMORY_MAX_CHARS = 3000   # max memory chars injected into prompt (saves tokens)
# =====================

#Payton Smyth — Python 3 standard library imports (runs out of the box with zero SDKs)
import subprocess
import re
import sys
import io
import time
import signal
import atexit
import json
import urllib.request
import urllib.error
import traceback
import shutil
try:
    import termios
except ImportError:
    termios = None

# Safe UTF-8 encoding setup (won't crash in IDLE/launchers without .buffer)
for _name in ("stdout", "stdin"):
    _stream = getattr(sys, _name, None)
    if _stream is not None:
        try:
            if hasattr(_stream, "reconfigure"):
                _stream.reconfigure(encoding="utf-8", errors="replace")
            elif hasattr(_stream, "buffer") and getattr(_stream, "encoding", "").lower() != "utf-8":
                setattr(sys, _name, io.TextIOWrapper(
                    _stream.buffer, encoding="utf-8", errors="replace", line_buffering=True))
        except Exception:
            pass

try:
    import requests as _requests
    _http_session = _requests.Session()
except ImportError:
    _requests = None  # fallback -> stdlib urllib.request
    _http_session = None

_base = API_BASE.rstrip("/")
if _base.endswith("/chat/completions"):
    _base = _base[:-len("/chat/completions")]
API_URL = _base + "/chat/completions"

#Payton Smyth — system prompt assembly and OS execution rules
_MODE_PROMPT = "You work STEP-BY-STEP WITH user confirmation: propose a command on each step, and if the user approves it, its output will be returned to you in the next message.\n" if CONFIRM_EACH_CMD else "You work STEP-BY-STEP WITHOUT user confirmation: every command you issue executes automatically and its output is returned to you in the next message.\n"
SYSTEM_PROMPT = (
    "You are an autonomous AI agent with access to Linux Bash.\n"
    + _MODE_PROMPT +
    "RULES:\n"
    "1. On each step output EXACTLY ONE command block:\n"
    "   ```bash\n"
    "   command\n"
    "   ```\n"
    "2. Never fabricate execution output — wait for real command output.\n"
    "3. Use absolute paths (/home/...).\n"
    "4. To read: cat path\n"
    "5. To list: ls -la path\n"
    "6. To create folder: mkdir -p path\n"
    "7. If a command fails — analyze the error and fix your approach on the next step.\n"
    "8. When the task is FULLY done — reply WITHOUT a code block: give a brief summary of what was done.\n"
    "9. Reply in English, concisely and to the point."
    + ("\n10. Save important long-term facts (project paths, stack, findings) in a separate ```memory\nfact\n``` block (no shell commands needed; task log is recorded automatically)." if MEMORY_ENABLED else "")
)

ALLOWED_FENCES = ("", "bash", "sh", "shell", "zsh")
CURRENT_CWD = os.getcwd()
_CWD_MARKER = "__PAYTON_CWD__:"
#Payton Smyth — persistent local Markdown memory in paytonsmyth_memory.md (0 extra API calls)
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
MEMORY_FILE = os.path.join(_SCRIPT_DIR, "paytonsmyth_memory.md")
_MEM_LOG_SEP = "<!-- PAYTON_SESSION_LOG -->"
_MEM_TITLE = "# Payton Smyth Agent Memory"
_MEM_INTRO = "> You can read, manually edit, or share this file with another AI for analysis. Only notes and recent log entries are sent to the API (saving tokens)."
_MEM_NOTES_HDR = "## Key Notes & Context"
_MEM_LOG_HDR = "## Completed Tasks Log"
_MEM_PROMPT_HDR = "PERSISTENT MEMORY (paytonsmyth_memory.md):"

def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""

def _write_text_atomic(path, text):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        pass

def _ensure_memory_file():
    if os.path.isfile(MEMORY_FILE):
        return _read_text(MEMORY_FILE)
    tpl = f"{_MEM_TITLE}\n{_MEM_INTRO}\n\n{_MEM_NOTES_HDR}\n\n{_MEM_LOG_SEP}\n{_MEM_LOG_HDR}\n"
    _write_text_atomic(MEMORY_FILE, tpl)
    return tpl

def load_memory_context():
    if not MEMORY_ENABLED or not os.path.isfile(MEMORY_FILE):
        return ""
    raw = _read_text(MEMORY_FILE).strip()
    if not raw:
        return ""
    body_lines = [ln for ln in raw.splitlines() if ln.strip() not in (_MEM_TITLE, _MEM_INTRO)]
    clean = "\n".join(body_lines).strip()
    if _MEM_LOG_SEP in clean:
        notes_part, log_part = clean.split(_MEM_LOG_SEP, 1)
    else:
        notes_part, log_part = clean, ""
    notes_text = notes_part.strip() if notes_part.strip() not in ("", _MEM_NOTES_HDR) else ""
    log_text = log_part.strip() if log_part.strip() not in ("", _MEM_LOG_HDR) else ""
    if not notes_text and not log_text:
        return ""
    budget = max(400, MEMORY_MAX_CHARS)
    if len(notes_text) > int(budget * 0.6):
        notes_text = notes_text[:int(budget * 0.6)].rstrip()
    rem = max(0, budget - len(notes_text) - (2 if notes_text and log_text else 0))
    if log_text and len(log_text) > rem:
        rem_body = max(0, rem - len(_MEM_LOG_HDR) - 6)
        if rem_body > 40:
            tail = log_text[-rem_body:]
            cut = tail.find("\n### [")
            if cut == -1:
                cut = tail.find("\n")
            if cut != -1:
                tail = tail[cut + 1:]
            log_text = (_MEM_LOG_HDR + "\n...\n" + tail).strip() if tail.strip() else ""
        else:
            log_text = ""
    parts = [p for p in (notes_text, log_text) if p]
    return "\n\n".join(parts).strip()

def build_system_prompt():
    mem = load_memory_context()
    if mem:
        return SYSTEM_PROMPT + "\n\n" + _MEM_PROMPT_HDR + "\n" + mem
    return SYSTEM_PROMPT

def extract_memory_notes(text):
    return [b.strip() for b in re.findall(r"```memory[ \t]*\n(.*?)```", text or "", re.DOTALL) if b.strip()]

def append_memory_notes(notes):
    if not MEMORY_ENABLED or not notes:
        return
    raw = _ensure_memory_file()
    if _MEM_LOG_SEP in raw:
        head, tail = raw.split(_MEM_LOG_SEP, 1)
    else:
        head, tail = raw.rstrip() + "\n\n", "\n" + _MEM_LOG_HDR + "\n"
    added = []
    for block in notes:
        for ln in block.splitlines():
            item = ln.strip()
            if not item:
                continue
            if not item.startswith(("- ", "* ")):
                item = "- " + item
            if item not in head:
                added.append(item)
    if not added:
        return
    updated = head.rstrip() + "\n" + "\n".join(added) + "\n\n" + _MEM_LOG_SEP + tail
    _write_text_atomic(MEMORY_FILE, updated)

def append_session_log(user_task, cmds_run, final_answer):
    if not MEMORY_ENABLED or not (user_task or "").strip():
        return
    ts = time.strftime("%Y-%m-%d %H:%M")
    one_task = re.sub(r"\s+", " ", user_task).strip()[:180]
    stripped = re.sub(r"```.*?```", "", final_answer or "", flags=re.DOTALL)
    one_summary = re.sub(r"\s+", " ", stripped).strip()[:240] or "-"
    cmds_preview = "; ".join(c.splitlines()[0].strip()[:60] for c in cmds_run[:4]) or "-"
    entry = (
        f"\n### [{ts}] cwd: {CURRENT_CWD}\n"
        f"- Task: {one_task}\n"
        f"- Cmds ({len(cmds_run)}): {cmds_preview}\n"
        f"- Summary: {one_summary}\n"
    )
    raw = _ensure_memory_file()
    _write_text_atomic(MEMORY_FILE, raw.rstrip() + "\n" + entry)

messages = [{"role": "system", "content": build_system_prompt()}]

#Payton Smyth — destructive command filter and child process-tree termination
DANGEROUS_PATTERNS = [
    r'\brm\b(?=.*(?:\s-[a-z]*r|\s--recursive))(?=.*(?:\s-[a-z]*f|\s--force|\s--no-preserve-root)).*(?:\s"?/(?:etc|usr|bin|sbin|lib|lib64|boot|var|root|home|["\s]|$|\*)|(?:\s"?~|\s"?\$home)(?:/?\*|/?(?:["\s]|$)))',
    r'\brm\b.*\s--no-preserve-root\b',
    r'\bfind\s+/(?:\s+|$).*\s-delete\b',
    r'\b(?:mkfs(?:\.[a-z0-9]+)?|wipefs|fdisk|parted|sfdisk|cfdisk)\b',
    r'\bdd\b.*\bof=/dev/(?:sd|nvme|vd|hd|mmcblk|loop|dm-)',
    r'>\s*/dev/(?:sd|nvme|vd|hd|mmcblk)',
    r'\bshred\b.*/dev/',
    r'\b(?:chmod|chown)\b.*(?:-r|--recursive).*\s"?/(?:etc|usr|bin|sbin|lib|lib64|boot|var|["\s]|$|\*)',
    r':\s*\(\s*\)\s*\{',
    r'\b(?:shutdown|reboot|poweroff|halt|init\s+[06]|telinit\s+[06])\b',
    r'\b(?:curl|wget)\b.*\|\s*(?:sudo\s+)?(?:ba|z)?sh\b',
    r'/proc/sysrq-trigger',
]

def is_dangerous(cmd):
    low = re.sub(r"\s+", " ", cmd.replace("'", '"')).strip().lower()
    return any(re.search(p, low) for p in DANGEROUS_PATTERNS)

def limit_history():
    global messages
    messages[0] = {"role": "system", "content": build_system_prompt()}
    if len(messages) > MAX_HISTORY:
        tail = messages[-(MAX_HISTORY - 1):]
        while tail and tail[0].get("role") != "user":
            tail.pop(0)
        messages = [messages[0]] + tail

def _kill_proc_tree(proc):
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    for _pipe in (proc.stdout, proc.stderr):
        if _pipe is not None:
            try:
                _pipe.close()
            except Exception:
                pass
    try:
        proc.wait(timeout=3)
    except Exception:
        pass

#Payton Smyth — Ctrl+K abort hotkey handler and terminal input control
_BUILTIN_INPUT = input
_ORIG_TTY = None

def _restore_hotkeys():
    global _ORIG_TTY
    if _ORIG_TTY is not None and termios is not None:
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _ORIG_TTY)
        except Exception:
            pass
        _ORIG_TTY = None

def _setup_hotkeys():
    global _ORIG_TTY
    try:
        is_tty = bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        is_tty = False
    if is_tty and termios is not None and _ORIG_TTY is None:
        try:
            fd = sys.stdin.fileno()
            _ORIG_TTY = termios.tcgetattr(fd)
            attrs = termios.tcgetattr(fd)
            attrs[6][termios.VINTR] = b"\x0b"
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            atexit.register(_restore_hotkeys)
        except Exception:
            _ORIG_TTY = None

def _read_input(prompt=""):
    s = input(prompt)
    if "\x0b" in s:
        raise KeyboardInterrupt
    return s.replace("\x03", "")

#Payton Smyth — shell command runner with persistent working directory (CURRENT_CWD)
def _resolve_cwd():
    global CURRENT_CWD
    if not CURRENT_CWD or not os.path.isdir(CURRENT_CWD):
        try:
            CURRENT_CWD = os.getcwd()
        except OSError:
            CURRENT_CWD = os.path.expanduser("~")
    return CURRENT_CWD

def _extract_cwd(stdout):
    global CURRENT_CWD
    text = stdout or ""
    matches = re.findall(r"(?:^|\r?\n)" + _CWD_MARKER + r"([^\r\n]*)", text)
    if matches:
        cand = matches[-1].strip()
        if cand and os.path.isdir(cand):
            CURRENT_CWD = os.path.abspath(cand)
        text = re.sub(r"(?:\r?\n)?" + _CWD_MARKER + r"[^\r\n]*(?:\r?\n)?", "\n", text)
    return text

def run_sh(cmd):
    prev_cwd = _resolve_cwd()
    proc = None
    try:
        shell_bin = shutil.which("bash") or "/bin/sh"
        wrapped_cmd = (
            '__ps_pwd() { printf "\\n' + _CWD_MARKER + '%s\\n" "$PWD"; }; ' +
            'trap __ps_pwd EXIT\n' + cmd
        )
        proc = subprocess.Popen(
            [shell_bin, "-c", wrapped_cmd],
            cwd=prev_cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            text=True, encoding='utf-8', errors='replace',
            start_new_session=True
        )
        stdout, stderr = proc.communicate(timeout=CMD_TIMEOUT)
        stdout = _extract_cwd(stdout)
        out = (stdout or "").strip()
        if (stderr or "").strip():
            out += f"\n[ERROR]: {stderr.strip()}"
        if not out:
            out = "[Completed with no output]" + (f" -> {CURRENT_CWD}" if CURRENT_CWD != prev_cwd else "")
    except KeyboardInterrupt:
        if proc is not None:
            _kill_proc_tree(proc)
        raise
    except subprocess.TimeoutExpired:
        if proc is not None:
            _kill_proc_tree(proc)
        out = f"[ERROR: timeout {CMD_TIMEOUT} sec — child process tree terminated]"
    except Exception as e:
        if proc is not None:
            _kill_proc_tree(proc)
        out = f"[ERROR: {e}]"
    if len(out) > MAX_OUTPUT_CHARS:
        out = out[:MAX_OUTPUT_CHARS] + f"\n...[output truncated, {len(out)} chars total]"
    return out

def extract_cmds(text):
    cmds = []
    for lang, body in re.findall(r'```([a-zA-Z0-9_-]*)[ \t]*\n(.*?)```', text, re.DOTALL):
        if lang.lower() in ALLOWED_FENCES and body.strip():
            cmds.append(body.strip())
    return cmds[:1]

#Payton Smyth — resilient LLM API client with retries and urllib.request fallback
_RETRY_DELAYS = (2, 3, 5)

def _wait_retry(attempt, reason, retry_after=None):
    delay = float(_RETRY_DELAYS[attempt])
    if retry_after:
        try:
            ra = float(str(retry_after).strip())
            if ra > 0:
                delay = min(max(delay, ra), 15.0)
        except ValueError:
            pass
    print(f"  ⏳ Transient API issue ({reason}) — retry {attempt + 1}/{len(_RETRY_DELAYS)} in {delay:g}s...")
    time.sleep(delay)

def ask_model():
    """Single API request via requests — no openai/pydantic/httpx"""
    limit_history()
    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    payload = {"model": MODEL, "messages": messages, "temperature": 0.2}
    data = None
    for attempt in range(len(_RETRY_DELAYS) + 1):
        if _requests is not None and _http_session is not None:
            try:
                r = _http_session.post(API_URL, headers=headers, json=payload, timeout=(15, 180))
            except _requests.exceptions.RequestException as e:
                if attempt < len(_RETRY_DELAYS):
                    _wait_retry(attempt, type(e).__name__)
                    continue
                raise RuntimeError(f"Network error: {e}") from None
            if r.status_code != 200:
                if (r.status_code in (408, 429) or 500 <= r.status_code < 600) and attempt < len(_RETRY_DELAYS):
                    ra = (getattr(r, "headers", None) or {}).get("Retry-After")
                    _wait_retry(attempt, f"HTTP {r.status_code}", ra)
                    continue
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")
            try:
                data = r.json()
            except ValueError:
                if attempt < len(_RETRY_DELAYS):
                    _wait_retry(attempt, "Invalid JSON")
                    continue
                raise RuntimeError(f"Invalid JSON response: {r.text[:400]}") from None
        else:
            req = urllib.request.Request(
                API_URL, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    raw_body = resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")[:500]
                if (e.code in (408, 429) or 500 <= e.code < 600) and attempt < len(_RETRY_DELAYS):
                    ra = e.headers.get("Retry-After") if e.headers else None
                    _wait_retry(attempt, f"HTTP {e.code}", ra)
                    continue
                raise RuntimeError(f"HTTP {e.code}: {body}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt < len(_RETRY_DELAYS):
                    _wait_retry(attempt, type(e).__name__)
                    continue
                raise RuntimeError(f"Network error: {e}") from None
            try:
                data = json.loads(raw_body)
            except ValueError:
                if attempt < len(_RETRY_DELAYS):
                    _wait_retry(attempt, "Invalid JSON")
                    continue
                raise RuntimeError(f"Invalid JSON response: {raw_body[:400]}") from None
        break
    choices = (data or {}).get("choices") or []
    if not choices:
        raise RuntimeError(f"Invalid API response: {str(data)[:400]}")
    answer = choices[0].get("message", {}).get("content") or ""
    messages.append({"role": "assistant", "content": answer})
    return answer

#Payton Smyth — step-by-step autonomous loop and interactive CLI session (/memory, /clear)
def agent_loop(user_task=""):
    """Autonomous step-by-step task execution without approval"""
    executed_cmds = []
    for step in range(1, MAX_STEPS + 1):
        answer = ask_model()
        _notes = extract_memory_notes(answer)
        if MEMORY_ENABLED and _notes:
            append_memory_notes(_notes)
            print("💾 Note saved to paytonsmyth_memory.md")
        print(f"\nAgent (step {step}/{MAX_STEPS}):\n{answer}\n")

        cmds = extract_cmds(answer)
        if not cmds:
            append_session_log(user_task, executed_cmds, answer)
            return

        results = []
        for cmd in cmds:
            print(f"▶ Executing: {cmd}")
            print("-" * 50)
            if SAFETY_FILTER and is_dangerous(cmd):
                result = "[BLOCKED by safety filter: potentially destructive command. Find a safe alternative approach.]"
            elif CONFIRM_EACH_CMD:
                _ans = _read_input("  Execute command? [y/N]: ").strip().lower()
                if _ans in ("y", "yes"):
                    result = run_sh(cmd)
                    executed_cmds.append(cmd)
                else:
                    result = "[SKIPPED by user: command was not executed. Propose a safe alternative or ask the user.]"
            else:
                result = run_sh(cmd)
                executed_cmds.append(cmd)
            print(result)
            print("-" * 50)
            results.append(f"[{CURRENT_CWD}] $ {cmd}\n{result}")

        messages.append({
            "role": "user",
            "content": "Execution results:\n" + "\n\n".join(results) +
                       "\n\nContinue: next step with ONE command, or final summary without a code block if the task is complete."
        })

    print(f"\n⚠ Step limit reached ({MAX_STEPS}).")
    messages.append({
        "role": "user",
        "content": "Step limit exhausted. Without commands: briefly summarize what was done and what remains."
    })
    final = ask_model()
    _notes = extract_memory_notes(final)
    if MEMORY_ENABLED and _notes:
        append_memory_notes(_notes)
        print("💾 Note saved to paytonsmyth_memory.md")
    print(f"\nAgent (summary):\n{final}\n")
    append_session_log(user_task, executed_cmds, final)

def main():
    print("=" * 50)
    print(" Agent Payton Smyth is up and running (confirmation mode [y/N], API via requests/urllib)" if CONFIRM_EACH_CMD else " Agent Payton Smyth is up and running (autonomous mode, API via requests)")
    print(f" API: {API_URL}")
    print(f" Model: {MODEL}")
    print(f" History: {MAX_HISTORY} messages | Steps per task: {MAX_STEPS}")
    if MEMORY_ENABLED:
        print(f" Memory: {os.path.basename(MEMORY_FILE)} (/memory — memory info, /clear — reset agent memory)")
    print(" Ctrl+K while running — abort task")
    print("=" * 50)
    print("\nExamples:")
    print("  • Create folder ~/Test and put file hello.txt with text Hello")
    print("  • Exit: exit\n")

    _setup_hotkeys()
    try:
        while True:
            try:
                user = _read_input("You: ").strip()
            except (KeyboardInterrupt, EOFError):
                print("\nBye!")
                break

            if not user or user.lower() in ('exit', "quit"):
                print("Bye!")
                break

            if user.lower() in ("/clear", "/reset"):
                if os.path.isfile(MEMORY_FILE):
                    try:
                        os.remove(MEMORY_FILE)
                    except OSError:
                        pass
                messages[:] = [{"role": "system", "content": build_system_prompt()}]
                print("🧹 Agent memory reset (session history and paytonsmyth_memory.md cleared).")
                continue
            if user.lower() == "/memory":
                _mexists = os.path.isfile(MEMORY_FILE)
                _mstatus = "active" if _mexists else "will be created after first task"
                _mchars = len(_read_text(MEMORY_FILE)) if _mexists else 0
                print(f"💾 Memory file: {MEMORY_FILE} ({_mstatus}, {_mchars} chars). Edit freely or share with any AI.")
                continue

            messages.append({"role": "user", "content": user})

            try:
                agent_loop(user)
            except KeyboardInterrupt:
                print("\n⏹ Task interrupted by user (Ctrl+K).")
                while messages and messages[-1]["role"] == "user":
                    messages.pop()
            except Exception as e:
                print(f"\n❌ Error: {e}\n")
                traceback.print_exc()
                while messages and messages[-1]["role"] == "user":
                    messages.pop()
    finally:
        _restore_hotkeys()


if __name__ == "__main__":
    if not API_BASE.strip() or not MODEL.strip():
        print("Please configure API_BASE, API_KEY (if required), and MODEL at the top of paytonsmyth.py before running.")
        sys.exit(1)
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        print("\n❌ CRITICAL ERROR:\n")
        traceback.print_exc()
        input("\nPress Enter to exit...")


# =====================================================================
# Copyright (c) 2026 Payton Smyth (https://paytonsmyth.com)
# SPDX-License-Identifier: MS-RL
#
# Microsoft Reciprocal License (Ms-RL)
#
# This license governs use of the accompanying software. If you use the software, you
# accept this license. If you do not accept the license, do not use the software.
#
# 1.  Definitions
# The terms "reproduce," "reproduction," "derivative works," and "distribution" have
# the same meaning here as under U.S. copyright law.
#
# A "contribution" is the original software, or any additions or changes to the
# software.
#
# A "contributor" is any person that distributes its contribution under this license.
#
# "Licensed patents" are a contributor's patent claims that read directly on its
# contribution.
#
# 2.  Grant of Rights
# (A) Copyright Grant- Subject to the terms of this license, including the license
# conditions and limitations in section 3, each contributor grants you a
# non-exclusive, worldwide, royalty-free copyright license to reproduce its
# contribution, prepare derivative works of its contribution, and distribute its
# contribution or any derivative works that you create.
#
# (B) Patent Grant- Subject to the terms of this license, including the license
# conditions and limitations in section 3, each contributor grants you a
# non-exclusive, worldwide, royalty-free license under its licensed patents to make,
# have made, use, sell, offer for sale, import, and/or otherwise dispose of its
# contribution in the software or derivative works of the contribution in the
# software.
#
# 3.  Conditions and Limitations
# (A) Reciprocal Grants- For any file you distribute that contains code from the
# software (in source code or binary format), you must provide recipients the source
# code to that file along with a copy of this license, which license will govern that
# file. You may license other files that are entirely your own work and do not contain
# code from the software under any terms you choose.
#
# (B) No Trademark License- This license does not grant you rights to use any
# contributors' name, logo, or trademarks.
#
# (C) If you bring a patent claim against any contributor over patents that you claim
# are infringed by the software, your patent license from such contributor to the
# software ends automatically.
#
# (D) If you distribute any portion of the software, you must retain all copyright,
# patent, trademark, and attribution notices that are present in the software.
#
# (E) If you distribute any portion of the software in source code form, you may do so
# only under this license by including a complete copy of this license with your
# distribution. If you distribute any portion of the software in compiled or object
# code form, you may only do so under a license that complies with this license.
#
# (F) The software is licensed "as-is." You bear the risk of using it. The
# contributors give no express warranties, guarantees, or conditions. You may have
# additional consumer rights under your local laws which this license cannot change.
# To the extent permitted under your local laws, the contributors exclude the implied
# warranties of merchantability, fitness for a particular purpose and
# non-infringement.
