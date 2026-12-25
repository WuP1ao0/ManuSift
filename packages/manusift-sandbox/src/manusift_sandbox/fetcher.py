"""P2-02: Allowlisted Security-Hardened CAS Fetcher, Zip-Bomb Guard & Pure-Bytes Pickle Scanner.

Layer 2b defense-in-depth acquisition layer enforcing:
- HTTPS + domain allowlist + private/loopback/link-local/metadata IP SSRF blocking;
- Pure-bytes Python pickle protocol 0..5 opcode scanning (ZERO ``import pickle``);
- Zip-slip, symlink, max-file (10,000), compression-ratio (100:1), and byte-budget archive guards;
- Budget-capped streaming download into immutable ``CasStore`` blobs with SHA-256 verification.
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import logging
import os
import socket
import struct
import tarfile
import zipfile
from collections.abc import Collection
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from manusift_primitives.cas import CasStore, atomic_write_bytes, validate_archive_member_path
from manusift_primitives.escalation import ResourceHandle
from manusift_primitives.path_utils import coerce_concrete_path, existing_file_path

logger = logging.getLogger("manusift.sandbox.fetcher")

DEFAULT_ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "api.crossref.org",
        "doi.org",
        "dx.doi.org",
        "api.openalex.org",
        "openalex.org",
        "api.semanticscholar.org",
        "semanticscholar.org",
        "arxiv.org",
        "export.arxiv.org",
        "eutils.ncbi.nlm.nih.gov",
        "www.ncbi.nlm.nih.gov",
        "ncbi.nlm.nih.gov",
        "pmc.ncbi.nlm.nih.gov",
        "pubmed.ncbi.nlm.nih.gov",
        "ftp.ncbi.nlm.nih.gov",
        "openreview.net",
        "api.openreview.net",
        "api2.openreview.net",
        "zenodo.org",
        "figshare.com",
        "api.figshare.com",
        "ndownloader.figshare.com",
        "datadryad.org",
        "dataverse.harvard.edu",
        "osf.io",
        "api.osf.io",
        "files.osf.io",
        "archive.softwareheritage.org",
        "github.com",
        "api.github.com",
        "raw.githubusercontent.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "gitlab.com",
        "huggingface.co",
        "hf.co",
        "cdn-lfs.huggingface.co",
        "cdn-lfs-us-1.huggingface.co",
        "www.ebi.ac.uk",
        "ebi.ac.uk",
        "ftp.sra.ebi.ac.uk",
        "ftp.ebi.ac.uk",
        "rcsb.org",
        "www.rcsb.org",
        "data.rcsb.org",
        "files.rcsb.org",
        "materialsproject.org",
        "api.materialsproject.org",
        "next-gen.materialsproject.org",
    }
)

_BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
        "instance-data",
    }
)

_DANGEROUS_PICKLE_MODULES: frozenset[str] = frozenset(
    {
        "os",
        "posix",
        "nt",
        "subprocess",
        "shutil",
        "socket",
        "urllib",
        "requests",
        "httpx",
        "ctypes",
        "importlib",
        "sys",
        "pty",
        "commands",
        "popen2",
        "webbrowser",
        "runpy",
        "code",
        "codeop",
        "marshal",
        "pickle",
        "_pickle",
        "cPickle",
        "bdb",
        "pdb",
        "signal",
        "ssl",
        "http",
        "ftplib",
        "smtplib",
        "cffi",
        "multiprocessing",
        "asyncio",
    }
)

_DANGEROUS_BUILTIN_CALLABLES: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "execfile",
        "compile",
        "__import__",
        "open",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "input",
        "breakpoint",
    }
)

_PICKLE_EXTENSIONS: frozenset[str] = frozenset({".pkl", ".pickle", ".pt", ".pth", ".ckpt", ".bin"})
_ARCHIVE_EXTENSIONS: tuple[str, ...] = (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar", ".zip")


class SandboxSecurityError(ValueError):
    """Structured security / policy error raised by Layer 2b fetcher guards."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = dict(details or {})


class FetchSecurityError(SandboxSecurityError):
    """Raised when a URL fails HTTPS, SSRF, or domain-allowlist verification."""


class FetchBudgetError(SandboxSecurityError):
    """Raised when streamed bytes exceed ``max_bytes_budget``."""


class ChecksumMismatchError(SandboxSecurityError):
    """Raised when downloaded bytes do not match ``expected_sha256``."""


class ArchiveBombError(SandboxSecurityError):
    """Raised when an archive violates zip-slip, symlink, count, ratio, or byte limits."""


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_forbidden_ip(ip_obj.ipv4_mapped)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def _try_parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    stripped = host.strip("[]")
    try:
        return ipaddress.ip_address(stripped)
    except ValueError:
        pass
    # Catch integer / hex single-token IPv4 tricks like http://2130706433 or 0x7f000001
    if stripped.isdigit() or stripped.lower().startswith("0x"):
        try:
            num = int(stripped, 0)
            if 0 <= num <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(num)
        except ValueError:
            pass
    return None


def validate_fetch_url(
    url: str,
    *,
    allowed_domains: Collection[str] | None = None,
    allow_http: bool = False,
    resolve_dns: bool = False,
) -> dict[str, Any]:
    """Validate ``url`` against HTTPS, SSRF IP/metadata blocks, and domain allowlist."""
    if not isinstance(url, str) or not url.strip():
        raise FetchSecurityError(
            "Fetch URL must be a non-empty string", error_code="E_FETCH_INVALID_URL"
        )
    raw = url.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise FetchSecurityError(
            "Fetch URL contains control characters", error_code="E_FETCH_INVALID_URL"
        )

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    if scheme not in allowed_schemes:
        raise FetchSecurityError(
            f"Disallowed URL scheme {scheme!r}; only {allowed_schemes} permitted",
            error_code="E_FETCH_SCHEME_BLOCKED",
            details={"scheme": scheme},
        )
    if parts.username or parts.password:
        raise FetchSecurityError(
            "Embedded credentials in fetch URL are forbidden",
            error_code="E_FETCH_CREDENTIALS_BLOCKED",
        )

    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise FetchSecurityError("Fetch URL missing hostname", error_code="E_FETCH_INVALID_URL")

    # Block localhost / cloud metadata names
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith((".local", ".internal", ".localhost")):
        raise FetchSecurityError(
            f"SSRF blocked forbidden internal hostname: {hostname!r}",
            error_code="E_FETCH_SSRF_BLOCKED",
            details={"hostname": hostname},
        )

    # Block raw IP literals (and private/loopback/link-local/metadata IPs)
    ip_lit = _try_parse_ip_literal(hostname)
    if ip_lit is not None:
        if _is_forbidden_ip(ip_lit):
            raise FetchSecurityError(
                f"SSRF blocked non-public IP literal: {ip_lit}",
                error_code="E_FETCH_SSRF_BLOCKED",
                details={"ip": str(ip_lit)},
            )
        raise FetchSecurityError(
            f"Direct IP literal fetches are disallowed: {ip_lit}",
            error_code="E_FETCH_DOMAIN_NOT_ALLOWED",
            details={"ip": str(ip_lit)},
        )

    allowset = (
        frozenset(d.strip().lower().rstrip(".") for d in allowed_domains if d.strip())
        if allowed_domains is not None
        else DEFAULT_ALLOWED_DOMAINS
    )
    domain_ok = hostname in allowset or any(
        entry.startswith("*.") and hostname.endswith(entry[1:]) for entry in allowset
    )
    if not domain_ok:
        raise FetchSecurityError(
            f"Host {hostname!r} is not in the allowed scholarly domain allowlist",
            error_code="E_FETCH_DOMAIN_NOT_ALLOWED",
            details={"hostname": hostname},
        )

    if resolve_dns:
        port = parts.port or (443 if scheme == "https" else 80)
        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise FetchSecurityError(
                f"DNS resolution failed for {hostname!r}: {exc}",
                error_code="E_FETCH_DNS_FAILED",
                details={"hostname": hostname},
            ) from exc
        for info in addr_infos:
            resolved_ip = ipaddress.ip_address(info[4][0])
            if _is_forbidden_ip(resolved_ip):
                raise FetchSecurityError(
                    f"SSRF blocked DNS resolution of {hostname!r} to non-public IP {resolved_ip}",
                    error_code="E_FETCH_SSRF_BLOCKED",
                    details={"hostname": hostname, "resolved_ip": str(resolved_ip)},
                )

    return {
        "allowed": True,
        "url": raw,
        "scheme": scheme,
        "hostname": hostname,
    }


# ---------------------------------------------------------------------------
# Pure-Bytes Static Pickle Opcode Scanner (Protocols 0..5, ZERO `import pickle`)
# ---------------------------------------------------------------------------


def _is_dangerous_global(module: str, name: str) -> str | None:
    mod_clean = module.strip()
    name_clean = name.strip()
    top_mod = mod_clean.split(".", 1)[0]
    if top_mod in _DANGEROUS_PICKLE_MODULES:
        return f"dangerous_module:{mod_clean}.{name_clean}"
    if mod_clean in ("builtins", "__builtin__") and name_clean in _DANGEROUS_BUILTIN_CALLABLES:
        return f"dangerous_builtin:{mod_clean}.{name_clean}"
    if mod_clean == "operator" and name_clean in ("attrgetter", "methodcaller"):
        return f"dangerous_operator:{mod_clean}.{name_clean}"
    return None


def _read_line_bytes(data: bytes, pos: int) -> tuple[bytes, int]:
    nl = data.find(b"\n", pos)
    if nl == -1:
        return data[pos:], len(data)
    return data[pos:nl], nl + 1


def _decode_proto0_str(raw: bytes) -> str:
    text = raw.decode("latin-1", errors="replace").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    return text


def _scan_single_pickle_stream(
    data: bytes,
    *,
    member_name: str = "<root>",
) -> tuple[int | None, list[str], list[dict[str, Any]]]:
    """Scan raw pickle protocol 0..5 opcode bytes without importing ``pickle``."""
    n = len(data)
    pos = 0
    protocol: int | None = None
    stack: list[Any] = []
    memo: dict[int, Any] = {}
    globals_found: list[str] = []
    findings: list[dict[str, Any]] = []

    def _record_global(opcode_name: str, mod: str, attr: str, offset: int) -> None:
        qual = f"{mod}.{attr}"
        globals_found.append(qual)
        reason = _is_dangerous_global(mod, attr)
        if reason is not None:
            findings.append(
                {
                    "member": member_name,
                    "offset": offset,
                    "opcode": opcode_name,
                    "module": mod,
                    "name": attr,
                    "reason": reason,
                }
            )

    while pos < n:
        op_offset = pos
        op = data[pos]
        pos += 1

        # STOP ('.')
        if op == 0x2E:
            break

        # PROTO (0x80) - 1-byte protocol version
        if op == 0x80:
            if pos < n:
                protocol = data[pos]
                pos += 1
            continue

        # FRAME (0x95) - 8-byte LE frame size prefix (opcodes follow directly)
        if op == 0x95:
            pos = min(n, pos + 8)
            continue

        # GLOBAL ('c' = 0x63) and INST ('i' = 0x69): module\nname\n
        if op in (0x63, 0x69):
            mod_b, pos = _read_line_bytes(data, pos)
            name_b, pos = _read_line_bytes(data, pos)
            mod_s = mod_b.decode("utf-8", errors="replace").strip()
            name_s = name_b.decode("utf-8", errors="replace").strip()
            op_name = "GLOBAL" if op == 0x63 else "INST"
            _record_global(op_name, mod_s, name_s, op_offset)
            stack.append((mod_s, name_s))
            continue

        # STACK_GLOBAL (0x93): pops name then module from stack
        if op == 0x93:
            attr_obj = stack.pop() if stack else ""
            mod_obj = stack.pop() if stack else ""
            mod_s = mod_obj if isinstance(mod_obj, str) else str(mod_obj)
            attr_s = attr_obj if isinstance(attr_obj, str) else str(attr_obj)
            _record_global("STACK_GLOBAL", mod_s, attr_s, op_offset)
            stack.append((mod_s, attr_s))
            continue

        # Extension registry opcodes EXT1 / EXT2 / EXT4
        if op == 0x82:
            code = data[pos] if pos < n else 0
            pos = min(n, pos + 1)
            findings.append(
                {
                    "member": member_name,
                    "offset": op_offset,
                    "opcode": "EXT1",
                    "module": "copyreg",
                    "name": f"ext:{code}",
                    "reason": "unverifiable_extension_opcode",
                }
            )
            stack.append(None)
            continue
        if op == 0x83:
            code = struct.unpack_from("<H", data, pos)[0] if pos + 2 <= n else 0
            pos = min(n, pos + 2)
            findings.append(
                {
                    "member": member_name,
                    "offset": op_offset,
                    "opcode": "EXT2",
                    "module": "copyreg",
                    "name": f"ext:{code}",
                    "reason": "unverifiable_extension_opcode",
                }
            )
            stack.append(None)
            continue
        if op == 0x84:
            code = struct.unpack_from("<i", data, pos)[0] if pos + 4 <= n else 0
            pos = min(n, pos + 4)
            findings.append(
                {
                    "member": member_name,
                    "offset": op_offset,
                    "opcode": "EXT4",
                    "module": "copyreg",
                    "name": f"ext:{code}",
                    "reason": "unverifiable_extension_opcode",
                }
            )
            stack.append(None)
            continue

        # String / Unicode pushes (needed to track STACK_GLOBAL operands)
        if op == 0x8C:  # SHORT_BINUNICODE (1-byte uint len)
            if pos >= n:
                break
            length = data[pos]
            pos += 1
            text = data[pos : pos + length].decode("utf-8", errors="replace")
            pos = min(n, pos + length)
            stack.append(text)
            continue
        if op == 0x58:  # BINUNICODE ('X', 4-byte uint32 LE)
            if pos + 4 > n:
                break
            length = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            text = data[pos : pos + length].decode("utf-8", errors="replace")
            pos = min(n, pos + length)
            stack.append(text)
            continue
        if op == 0x8D:  # BINUNICODE8 (8-byte uint64 LE)
            if pos + 8 > n:
                break
            length = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
            text = data[pos : pos + min(length, n - pos)].decode("utf-8", errors="replace")
            pos = min(n, pos + length)
            stack.append(text)
            continue
        if op == 0x55:  # SHORT_BINSTRING ('U', 1-byte uint len)
            if pos >= n:
                break
            length = data[pos]
            pos += 1
            text = data[pos : pos + length].decode("latin-1", errors="replace")
            pos = min(n, pos + length)
            stack.append(text)
            continue
        if op == 0x54:  # BINSTRING ('T', 4-byte int32 LE)
            if pos + 4 > n:
                break
            length = max(0, struct.unpack_from("<i", data, pos)[0])
            pos += 4
            text = data[pos : pos + length].decode("latin-1", errors="replace")
            pos = min(n, pos + length)
            stack.append(text)
            continue
        if op in (0x53, 0x56):  # STRING ('S'), UNICODE ('V')
            line_b, pos = _read_line_bytes(data, pos)
            stack.append(_decode_proto0_str(line_b))
            continue

        # Bytes / Bytearray pushes
        if op == 0x43:  # SHORT_BINBYTES ('C', 1-byte len)
            if pos >= n:
                break
            length = data[pos]
            pos = min(n, pos + 1 + length)
            stack.append(b"")
            continue
        if op == 0x42:  # BINBYTES ('B', 4-byte uint32 LE)
            if pos + 4 > n:
                break
            length = struct.unpack_from("<I", data, pos)[0]
            pos = min(n, pos + 4 + length)
            stack.append(b"")
            continue
        if op in (0x8E, 0x96):  # BINBYTES8, BYTEARRAY8 (8-byte uint64 LE)
            if pos + 8 > n:
                break
            length = struct.unpack_from("<Q", data, pos)[0]
            pos = min(n, pos + 8 + length)
            stack.append(b"")
            continue

        # Memo operations
        if op == 0x94:  # MEMOIZE
            if stack:
                memo[len(memo)] = stack[-1]
            continue
        if op == 0x70:  # PUT ('p', decimal\n)
            line_b, pos = _read_line_bytes(data, pos)
            try:
                idx = int(line_b)
                if stack:
                    memo[idx] = stack[-1]
            except ValueError:
                pass
            continue
        if op == 0x71:  # BINPUT ('q', 1-byte)
            if pos < n:
                idx = data[pos]
                pos += 1
                if stack:
                    memo[idx] = stack[-1]
            continue
        if op == 0x72:  # LONG_BINPUT ('r', 4-byte uint32)
            if pos + 4 <= n:
                idx = struct.unpack_from("<I", data, pos)[0]
                pos += 4
                if stack:
                    memo[idx] = stack[-1]
            continue
        if op == 0x67:  # GET ('g', decimal\n)
            line_b, pos = _read_line_bytes(data, pos)
            try:
                stack.append(memo.get(int(line_b)))
            except ValueError:
                stack.append(None)
            continue
        if op == 0x68:  # BINGET ('h', 1-byte)
            if pos < n:
                stack.append(memo.get(data[pos]))
                pos += 1
            continue
        if op == 0x6A:  # LONG_BINGET ('j', 4-byte uint32)
            if pos + 4 <= n:
                idx = struct.unpack_from("<I", data, pos)[0]
                pos += 4
                stack.append(memo.get(idx))
            continue

        # Numeric & line-terminated scalar opcodes
        if op == 0x4B:  # BININT1 ('K', 1-byte)
            pos = min(n, pos + 1)
            stack.append(0)
            continue
        if op == 0x4D:  # BININT2 ('M', 2-byte)
            pos = min(n, pos + 2)
            stack.append(0)
            continue
        if op == 0x4A:  # BININT ('J', 4-byte)
            pos = min(n, pos + 4)
            stack.append(0)
            continue
        if op == 0x47:  # BINFLOAT ('G', 8-byte)
            pos = min(n, pos + 8)
            stack.append(0.0)
            continue
        if op == 0x8A:  # LONG1 (1-byte len + payload)
            if pos >= n:
                break
            length = data[pos]
            pos = min(n, pos + 1 + length)
            stack.append(0)
            continue
        if op == 0x8B:  # LONG4 (4-byte len + payload)
            if pos + 4 > n:
                break
            length = max(0, struct.unpack_from("<i", data, pos)[0])
            pos = min(n, pos + 4 + length)
            stack.append(0)
            continue
        if op in (0x49, 0x46, 0x4C, 0x50):  # INT 'I', FLOAT 'F', LONG 'L', PERSID 'P'
            _, pos = _read_line_bytes(data, pos)
            stack.append(None)
            continue

        # Zero-arg stack/container opcodes
        if op == 0x28:  # MARK '('
            stack.append(("__MARK__",))
        elif op == 0x30:  # POP '0'
            if stack:
                stack.pop()
        elif op == 0x31:  # POP_MARK '1'
            while stack and stack[-1] != ("__MARK__",):
                stack.pop()
            if stack:
                stack.pop()
        elif op == 0x32:  # DUP '2'
            if stack:
                stack.append(stack[-1])
        elif op in (0x4E, 0x88, 0x89, 0x5D, 0x29, 0x7D, 0x8F, 0x97):
            # NONE, NEWTRUE, NEWFALSE, EMPTY_LIST, EMPTY_TUPLE, EMPTY_DICT, EMPTY_SET, NEXT_BUFFER
            stack.append(None)
        elif op in (0x85, 0x86, 0x87):  # TUPLE1, TUPLE2, TUPLE3
            cnt = op - 0x84
            for _ in range(min(cnt, len(stack))):
                stack.pop()
            stack.append(())
        elif op in (0x74, 0x6C, 0x64, 0x91):  # TUPLE, LIST, DICT, FROZENSET (pop to MARK)
            while stack and stack[-1] != ("__MARK__",):
                stack.pop()
            if stack:
                stack.pop()
            stack.append(None)
        elif op in (0x52, 0x81):  # REDUCE ('R') / NEWOBJ: pops args, callable -> pushes result
            if len(stack) >= 2:
                stack.pop()
                stack.pop()
            stack.append(None)
        elif op == 0x92:  # NEWOBJ_EX
            for _ in range(min(3, len(stack))):
                stack.pop()
            stack.append(None)
        elif op in (0x61, 0x62):  # APPEND, BUILD
            if stack:
                stack.pop()
        elif op == 0x73:  # SETITEM
            for _ in range(min(2, len(stack))):
                stack.pop()
        elif op in (0x65, 0x75, 0x90, 0x6F):  # APPENDS, SETITEMS, ADDITEMS, OBJ
            while stack and stack[-1] != ("__MARK__",):
                stack.pop()
            if stack:
                stack.pop()
        elif op in (0x51, 0x98):  # BINPERSID, READONLY_BUFFER
            pass
        else:
            # Unknown byte in stream: advance safely without executing anything
            pass

    return protocol, globals_found, findings


def scan_pickle_bytes(
    data: bytes,
    *,
    max_zip_member_bytes: int = 64 * 1024 * 1024,
) -> dict[str, Any]:
    """Statically scan raw pickle or ZIP-wrapped PyTorch checkpoint bytes (ZERO ``import pickle``)."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"scan_pickle_bytes expects bytes, got {type(data).__name__}")
    raw = bytes(data)
    if not raw:
        return {
            "safe": True,
            "protocol": None,
            "globals_found": [],
            "findings": [],
            "scanned_members": [],
        }

    # PyTorch .pt / .ckpt files are ZIP containers holding data.pkl
    if raw[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                all_globals: list[str] = []
                all_findings: list[dict[str, Any]] = []
                scanned_members: list[str] = []
                detected_proto: int | None = None
                for info in sorted(zf.infolist(), key=lambda i: i.filename):
                    if info.is_dir():
                        continue
                    if not info.filename.lower().endswith((".pkl", ".pickle")):
                        continue
                    if info.file_size > max_zip_member_bytes:
                        all_findings.append(
                            {
                                "member": info.filename,
                                "offset": 0,
                                "opcode": "ZIP_MEMBER_LIMIT",
                                "module": "",
                                "name": "",
                                "reason": "pickle_member_exceeds_scan_budget",
                            }
                        )
                        continue
                    with zf.open(info, "r") as member_fh:
                        member_bytes = member_fh.read(max_zip_member_bytes + 1)
                    if len(member_bytes) > max_zip_member_bytes:
                        all_findings.append(
                            {
                                "member": info.filename,
                                "offset": 0,
                                "opcode": "ZIP_MEMBER_LIMIT",
                                "module": "",
                                "name": "",
                                "reason": "pickle_member_exceeds_scan_budget",
                            }
                        )
                        continue
                    proto, globs, finds = _scan_single_pickle_stream(
                        member_bytes, member_name=info.filename
                    )
                    if detected_proto is None and proto is not None:
                        detected_proto = proto
                    scanned_members.append(info.filename)
                    all_globals.extend(globs)
                    all_findings.extend(finds)
                return {
                    "safe": len(all_findings) == 0,
                    "protocol": detected_proto,
                    "globals_found": all_globals,
                    "findings": all_findings,
                    "scanned_members": scanned_members,
                }
        except zipfile.BadZipFile:
            pass

    proto, globs, finds = _scan_single_pickle_stream(raw, member_name="<root>")
    return {
        "safe": len(finds) == 0,
        "protocol": proto,
        "globals_found": globs,
        "findings": finds,
        "scanned_members": ["<root>"],
    }


# ---------------------------------------------------------------------------
# Bomb-Safe Archive Unpacker (Zip-Slip, Symlink, Count, Ratio, Byte Budget)
# ---------------------------------------------------------------------------


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0o170000
    return unix_mode in (0o120000, 0o010000, 0o020000, 0o060000, 0o140000)


def _archive_kind(path: Path) -> str:
    low = path.name.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        return "tar"
    if zipfile.is_zipfile(path):
        return "zip"
    if tarfile.is_tarfile(path):
        return "tar"
    return "unknown"


def safe_unpack_archive(
    archive_path: str | os.PathLike[str],
    dest_dir: str | os.PathLike[str],
    *,
    max_files: int = 10_000,
    max_unpacked_bytes: int = 524_288_000,
    max_compression_ratio: float = 100.0,
) -> dict[str, Any]:
    """Safely unpack a ``.zip`` or ``.tar*`` archive with full bomb & traversal guards."""
    src = existing_file_path(archive_path)
    if src is None:
        raise FileNotFoundError(f"Archive not found: {archive_path!r}")
    dest_coerced = coerce_concrete_path(dest_dir)
    if dest_coerced is None:
        raise ValueError(f"Invalid destination directory: {dest_dir!r}")

    dest_root = dest_coerced.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    archive_size = max(1, src.stat().st_size)
    kind = _archive_kind(src)
    if kind == "unknown":
        raise ArchiveBombError(
            f"Unsupported archive format: {src.name}",
            error_code="E_INGEST_ARCHIVE_BOMB",
            details={"archive": src.name},
        )

    extracted_members: list[str] = []
    total_bytes = 0
    file_count = 0
    ratio_min_bytes = 4096

    if kind == "zip":
        with zipfile.ZipFile(src, "r") as zf:
            infos = sorted(zf.infolist(), key=lambda i: i.filename)
            for info in infos:
                if _is_zip_symlink(info):
                    raise ArchiveBombError(
                        f"Archive member is a symlink or special device: {info.filename!r}",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"member": info.filename, "reason": "symlink_or_device"},
                    )
                if info.is_dir():
                    if info.filename.strip("/"):
                        try:
                            validate_archive_member_path(info.filename)
                        except ValueError as exc:
                            raise ArchiveBombError(
                                f"Unsafe archive directory path: {info.filename!r}",
                                error_code="E_INGEST_ARCHIVE_BOMB",
                                details={"member": info.filename, "reason": "zip_slip"},
                            ) from exc
                    continue

                file_count += 1
                if file_count > max_files:
                    raise ArchiveBombError(
                        f"Archive exceeds max file count ({max_files})",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"max_files": max_files, "reason": "max_files"},
                    )

                try:
                    rel_posix = validate_archive_member_path(info.filename)
                except ValueError as exc:
                    raise ArchiveBombError(
                        f"Zip-slip member path rejected: {info.filename!r}",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"member": info.filename, "reason": "zip_slip"},
                    ) from exc

                if info.file_size >= ratio_min_bytes:
                    denom = max(1, info.compress_size)
                    if (info.file_size / denom) > max_compression_ratio:
                        raise ArchiveBombError(
                            f"Zip bomb ratio exceeded on {info.filename!r}",
                            error_code="E_INGEST_ARCHIVE_BOMB",
                            details={
                                "member": info.filename,
                                "reason": "compression_ratio",
                                "ratio": round(info.file_size / denom, 2),
                            },
                        )

                target = (dest_root / Path(*rel_posix.parts)).resolve()
                try:
                    target.relative_to(dest_root)
                except ValueError as exc:
                    raise ArchiveBombError(
                        f"Resolved archive member escaped destination root: {info.filename!r}",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"member": info.filename, "reason": "zip_slip"},
                    ) from exc

                chunks: list[bytes] = []
                member_written = 0
                with zf.open(info, "r") as zfh:
                    while True:
                        chunk = zfh.read(65536)
                        if not chunk:
                            break
                        member_written += len(chunk)
                        total_bytes += len(chunk)
                        if total_bytes > max_unpacked_bytes:
                            raise ArchiveBombError(
                                f"Archive exceeds max unpacked byte budget ({max_unpacked_bytes})",
                                error_code="E_INGEST_ARCHIVE_BOMB",
                                details={"reason": "max_bytes", "limit": max_unpacked_bytes},
                            )
                        if member_written >= ratio_min_bytes:
                            denom = max(1, info.compress_size)
                            if (member_written / denom) > max_compression_ratio:
                                raise ArchiveBombError(
                                    f"Streamed zip bomb ratio exceeded on {info.filename!r}",
                                    error_code="E_INGEST_ARCHIVE_BOMB",
                                    details={
                                        "member": info.filename,
                                        "reason": "compression_ratio",
                                    },
                                )
                        chunks.append(chunk)

                atomic_write_bytes(target, b"".join(chunks))
                extracted_members.append(rel_posix.as_posix())

    else:
        with tarfile.open(src, "r:*") as tf:
            members = sorted(tf.getmembers(), key=lambda m: m.name)
            for member in members:
                if (
                    member.issym()
                    or member.islnk()
                    or member.isfifo()
                    or member.ischr()
                    or member.isblk()
                    or member.isdev()
                ):
                    raise ArchiveBombError(
                        f"Tar archive member is symlink/hardlink/device: {member.name!r}",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"member": member.name, "reason": "symlink_or_device"},
                    )
                if member.isdir():
                    if member.name.strip("./"):
                        try:
                            validate_archive_member_path(member.name)
                        except ValueError as exc:
                            raise ArchiveBombError(
                                f"Unsafe tar directory path: {member.name!r}",
                                error_code="E_INGEST_ARCHIVE_BOMB",
                                details={"member": member.name, "reason": "zip_slip"},
                            ) from exc
                    continue
                if not member.isreg():
                    continue

                file_count += 1
                if file_count > max_files:
                    raise ArchiveBombError(
                        f"Tar archive exceeds max file count ({max_files})",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"max_files": max_files, "reason": "max_files"},
                    )

                try:
                    rel_posix = validate_archive_member_path(member.name)
                except ValueError as exc:
                    raise ArchiveBombError(
                        f"Tar path traversal rejected: {member.name!r}",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"member": member.name, "reason": "zip_slip"},
                    ) from exc

                target = (dest_root / Path(*rel_posix.parts)).resolve()
                try:
                    target.relative_to(dest_root)
                except ValueError as exc:
                    raise ArchiveBombError(
                        f"Resolved tar member escaped destination root: {member.name!r}",
                        error_code="E_INGEST_ARCHIVE_BOMB",
                        details={"member": member.name, "reason": "zip_slip"},
                    ) from exc

                extracted_fh = tf.extractfile(member)
                if extracted_fh is None:
                    continue
                chunks = []
                with extracted_fh:
                    while True:
                        chunk = extracted_fh.read(65536)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > max_unpacked_bytes:
                            raise ArchiveBombError(
                                f"Tar archive exceeds max unpacked bytes ({max_unpacked_bytes})",
                                error_code="E_INGEST_ARCHIVE_BOMB",
                                details={"reason": "max_bytes", "limit": max_unpacked_bytes},
                            )
                        if (
                            total_bytes >= ratio_min_bytes
                            and (total_bytes / archive_size) > max_compression_ratio
                        ):
                            raise ArchiveBombError(
                                "Tar archive decompression ratio exceeded bomb ceiling",
                                error_code="E_INGEST_ARCHIVE_BOMB",
                                details={
                                    "reason": "compression_ratio",
                                    "ratio": round(total_bytes / archive_size, 2),
                                },
                            )
                        chunks.append(chunk)

                atomic_write_bytes(target, b"".join(chunks))
                extracted_members.append(rel_posix.as_posix())

    if total_bytes >= ratio_min_bytes and (total_bytes / archive_size) > max_compression_ratio:
        raise ArchiveBombError(
            "Overall archive decompression ratio exceeded bomb ceiling",
            error_code="E_INGEST_ARCHIVE_BOMB",
            details={
                "reason": "compression_ratio",
                "ratio": round(total_bytes / archive_size, 2),
            },
        )

    extracted_members.sort()
    return {
        "ok": True,
        "dest_dir": str(dest_root),
        "files_extracted": file_count,
        "total_bytes": total_bytes,
        "members": extracted_members,
    }


# ---------------------------------------------------------------------------
# Streaming CAS Fetcher
# ---------------------------------------------------------------------------


def _looks_like_pickle_file(url_path: str, data: bytes) -> bool:
    low = url_path.lower()
    if any(low.endswith(ext) for ext in _PICKLE_EXTENSIONS):
        return True
    # Pickle protocol 2..5 magic prefix (\x80\x02..\x80\x05)
    return len(data) >= 2 and data[0] == 0x80 and data[1] in (2, 3, 4, 5)


def _looks_like_archive_file(url_path: str) -> bool:
    low = url_path.lower()
    return any(low.endswith(ext) for ext in _ARCHIVE_EXTENSIONS)


def fetch_artifact_to_cas(
    url: str,
    cas_store: CasStore,
    *,
    expected_sha256: str | None = None,
    max_bytes_budget: int = 524_288_000,
    allowed_domains: Collection[str] | None = None,
    allow_network: bool = True,
    unpack: bool = False,
    http_client: Any = None,
    allow_http: bool = False,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Stream an allowlisted URL under byte budget, verify SHA-256 & pickle safety, store in CAS."""
    if max_bytes_budget <= 0:
        raise ValueError(f"max_bytes_budget must be positive, got {max_bytes_budget}")

    validation = validate_fetch_url(
        url,
        allowed_domains=allowed_domains,
        allow_http=allow_http,
    )

    if not allow_network:
        return {
            "ok": False,
            "status": "blocked",
            "error_code": "E_POLICY_NETWORK_DISABLED",
            "url": url,
            "never_guessed": True,
            "security_report": {"url_validation": validation, "network_disabled": True},
        }

    own_client = http_client is None
    client = httpx.Client(timeout=timeout_s, follow_redirects=False) if own_client else http_client

    current_url = url
    max_redirects = 5
    hasher = hashlib.sha256()
    buf = bytearray()
    content_type = "application/octet-stream"
    http_status = 200

    try:
        for _ in range(max_redirects + 1):
            with client.stream("GET", current_url) as resp:
                http_status = int(resp.status_code)
                if http_status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location") or resp.headers.get("Location")
                    if not location:
                        raise FetchSecurityError(
                            "Redirect response missing Location header",
                            error_code="E_FETCH_REDIRECT_ERROR",
                        )
                    # Re-validate every redirect target against SSRF + allowlist
                    validate_fetch_url(
                        location,
                        allowed_domains=allowed_domains,
                        allow_http=allow_http,
                    )
                    current_url = location
                    continue

                if http_status >= 400:
                    raise FetchSecurityError(
                        f"Upstream HTTP {http_status} fetching {current_url!r}",
                        error_code=(
                            "E_RESOLVE_ARTIFACT_MISSING"
                            if http_status == 404
                            else "E_FETCH_HTTP_ERROR"
                        ),
                        details={"http_status": http_status, "url": current_url},
                    )

                content_type = resp.headers.get("content-type", "application/octet-stream")
                cl_header = resp.headers.get("content-length")
                if cl_header is not None:
                    try:
                        declared_len = int(cl_header)
                    except ValueError:
                        declared_len = 0
                    if declared_len > max_bytes_budget:
                        raise FetchBudgetError(
                            f"Declared Content-Length {declared_len} exceeds budget {max_bytes_budget}",
                            error_code="E_POLICY_BUDGET_EXCEEDED",
                            details={
                                "declared_bytes": declared_len,
                                "max_bytes_budget": max_bytes_budget,
                            },
                        )

                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    if len(buf) + len(chunk) > max_bytes_budget:
                        raise FetchBudgetError(
                            f"Downloaded stream exceeded max_bytes_budget ({max_bytes_budget})",
                            error_code="E_POLICY_BUDGET_EXCEEDED",
                            details={"max_bytes_budget": max_bytes_budget},
                        )
                    buf.extend(chunk)
                    hasher.update(chunk)
                break
        else:
            raise FetchSecurityError(
                f"Exceeded maximum redirects ({max_redirects})",
                error_code="E_FETCH_REDIRECT_LOOP",
            )
    finally:
        if own_client:
            client.close()

    raw_bytes = bytes(buf)
    digest = hasher.hexdigest()

    if expected_sha256 is not None:
        want = expected_sha256.strip().lower()
        if digest != want:
            raise ChecksumMismatchError(
                f"SHA-256 mismatch: expected {want}, got {digest}",
                error_code="E_FETCH_CHECKSUM_MISMATCH",
                details={"expected_sha256": want, "actual_sha256": digest},
            )

    url_path = urlsplit(current_url).path
    pickle_scan: dict[str, Any] | None = None
    if _looks_like_pickle_file(url_path, raw_bytes):
        pickle_scan = scan_pickle_bytes(raw_bytes)

    stored_sha, blob_path = cas_store.put_bytes(raw_bytes)
    cas_uri = f"manusift://cas/{stored_sha}"
    media_type = content_type.split(";", 1)[0].strip() or "application/octet-stream"
    handle = ResourceHandle(
        uri=cas_uri,
        media_type=media_type,
        title=Path(url_path).name or stored_sha[:12],
        byte_size=len(raw_bytes),
        sha256=stored_sha,
    )

    unpacked_report: dict[str, Any] | None = None
    if unpack and _looks_like_archive_file(url_path):
        unpack_dest = cas_store.root / "unpacked" / stored_sha
        unpacked_report = safe_unpack_archive(
            blob_path,
            unpack_dest,
            max_unpacked_bytes=max_bytes_budget,
        )

    quarantined = pickle_scan is not None and not pickle_scan["safe"]
    security_report: dict[str, Any] = {
        "url_validation": validation,
        "checksum_verified": expected_sha256 is not None,
        "pickle_scan": pickle_scan,
        "quarantined": quarantined,
    }

    return {
        "ok": not quarantined,
        "status": "blocked" if quarantined else "ok",
        "error_code": "E_FETCH_UNSAFE_PICKLE" if quarantined else None,
        "url": current_url,
        "http_status": http_status,
        "sha256": stored_sha,
        "bytes": len(raw_bytes),
        "cas_uri": cas_uri,
        "handle": handle.to_dict(),
        "resource_handle": handle,
        "security_report": security_report,
        "unpacked": unpacked_report,
        "never_guessed": True,
    }


__all__ = [
    "DEFAULT_ALLOWED_DOMAINS",
    "ArchiveBombError",
    "ChecksumMismatchError",
    "FetchBudgetError",
    "FetchSecurityError",
    "SandboxSecurityError",
    "fetch_artifact_to_cas",
    "safe_unpack_archive",
    "scan_pickle_bytes",
    "validate_fetch_url",
]
