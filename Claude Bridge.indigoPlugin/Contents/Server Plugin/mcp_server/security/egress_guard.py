"""
Egress firewall for the outbound webhook feature.

A webhook lets a caller register a URL that ClaudeBridge will POST device/variable
state to. That is both a data-egress channel and a Server-Side Request Forgery
(SSRF) vector — without a guard, a caller could point a subscription at
http://127.0.0.1:8176/ (IWS itself), http://192.168.x/ (the LAN/router), or
http://169.254.169.254/ (cloud metadata) and have the plugin fire authenticated
POSTs at it. This module is the default-deny firewall that stops that.

Design stance (matches ClaudeBridge's deny-by-default ScopeManager):
  * Empty allowlist  => every target refused.
  * Validate TWICE   => create-time (UX) AND send-time (the real boundary, because
                        DNS can rebind between the two).
  * Connect to the IP you validated => vet_url returns the resolved IPs so the
                        caller can pin the connection and the HTTP client can't
                        re-resolve to a different address.
  * ipaddress is the single source of truth => never string-compare against
                        "127.0.0.1"; normalise every host/literal through it so
                        octal/hex/decimal/IPv4-mapped tricks can't smuggle a
                        blocked address past the gate.

Original ClaudeBridge implementation, stdlib only (ipaddress, socket, urllib.parse).
"""

import ipaddress
import re
import socket
from typing import List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit


def display_url(url: str) -> str:
    """A webhook URL fit for a log line or a listing: scheme and host (and a
    port other than the default), with any path or query replaced by '/***'.
    For Slack, Discord, IFTTT and the like the path is the credential."""
    try:
        p = urlsplit(str(url))
        host = p.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        try:
            port = p.port
        except ValueError:
            port = None
        out = f"{p.scheme}://{host}" if p.scheme else host
        if port and port != (443 if p.scheme == "https" else 80):
            out += f":{port}"
        if (p.path and p.path != "/") or p.query or p.fragment:
            out += "/***"
        return out
    except Exception:
        return "<unreadable URL>"


def scrub_url(text: str, url: str) -> str:
    """`text` (an error message, say) with every piece of `url` that could
    carry a credential - the whole URL, its path and its query, as written
    and as Python would quote them - replaced by display_url's mask. An
    error raised while sending can quote the URL whatever its cause, and
    for many receivers the path is the key."""
    text = str(text)
    try:
        p = urlsplit(str(url))
    except Exception:
        return text.replace(str(url), "<URL>") if url else text
    pieces = {str(url), p.path + ("?" + p.query if p.query else ""), p.path, p.query,
              p.fragment, p.netloc + p.path, p.path.lstrip("/")}
    # Each path segment and query value on its own too, as an error may quote
    # only part of the request line. Short ones ("v1", "id") stay readable.
    for part in re.split(r"[/?&=#]", p.path + "?" + p.query + "#" + p.fragment):
        if len(part) >= 4:
            pieces.add(part)
    forms = set()
    for piece in pieces:
        if not piece or piece == "/":
            continue
        forms.add(piece)
        forms.add(repr(piece)[1:-1])                      # as repr() quotes it
        forms.add(piece.encode("unicode_escape").decode("ascii"))
    # The scheme and host are shown anyway (display_url keeps them), so they
    # are held aside while the shorter pieces are masked: a path segment that
    # matches part of the host ("hooks" in hooks.example.com/hooks/KEY) must
    # not garble the host in the log line. A piece that contains the host is
    # masked before the host is held aside, so none of it shows.
    keep = sorted((k for k in {p.netloc, f"{p.scheme}://"} if len(k) > 3), key=len, reverse=True)
    ordered = [f for f in sorted(forms, key=len, reverse=True) if len(f) > 1]
    first = [f for f in ordered if any(k in f for k in keep)]
    held = {}
    for form in first + ["\x00hold\x00"] + [f for f in ordered if f not in first]:
        if form == "\x00hold\x00":
            for n, k in enumerate(keep):
                held[f"\x00{n}\x00"] = k
                text = text.replace(k, f"\x00{n}\x00")
            continue
        text = text.replace(form, "/***" if form != str(url) else display_url(url))
    for marker, k in held.items():
        text = text.replace(marker, k)
    return text


class EgressDenied(Exception):
    """Raised when a webhook target is not permitted. The message is safe to
    surface to the caller (it names the reason, not any secret)."""


class EgressUnresolved(EgressDenied):
    """The name could not be looked up just now, which says nothing about
    whether its address is allowed. Creating a webhook refuses it like any
    other denial; a delivery may try again."""


class EgressMoved(EgressUnresolved):
    """The receiver's name was allowed when the webhook was made and now leads
    to an address the firewall blocks, as a router's outage page or a hotel's
    sign-in page answers for every name. Nothing is sent to that address; the
    message is held and tried again."""


CONFIGURE = "Plugins > Claude Bridge > Configure"


def normal_host(host: str) -> str:
    """The one spelling of a host, for vetting, sending and the allow-list:
    lower case, no final dot, an address as Python writes it, and a name with
    letters outside ASCII in the form DNS uses. Raises ValueError for a name
    that has no such form."""
    host = str(host).strip().rstrip(".").lower()
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return host.encode("idna").decode("ascii").rstrip(".").lower() if host else host


_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
_HOST_NAME = re.compile(rf"(?:\*\.)?{_LABEL}(?:\.{_LABEL})*")


def read_entry(raw: str) -> Tuple[str, object]:
    """One allow-list entry as ("range", network), ("address", text) or
    ("host", name or *.domain). Raises ValueError saying what is wrong with
    any other and, where it can be told, what to write instead."""
    text = str(raw).strip()
    if "/" in text:
        try:
            return "range", ipaddress.ip_network(text, strict=False)
        except ValueError:
            pass
    else:
        wildcard = text.startswith("*.")
        try:
            host = normal_host(text[2:] if wildcard else text)
        except ValueError:                       # UnicodeError is one
            host = ""
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not wildcard:
            return "address", str(_unmap(address))
        name = f"*.{host}" if wildcard else host
        # A name whose last part is a number is a mistyped address.
        if (address is None and len(host) <= 253 and _HOST_NAME.fullmatch(name)
                and not host.rsplit(".", 1)[-1].isdigit()):
            return "host", name
    raise ValueError(f"'{_shown_entry(text)}' is not a host name, *.domain, address or range"
                     + _suggestion(text))


def _shown_entry(text: str) -> str:
    """An entry fit for a log line or a reply: a pasted web address without
    its login, path or query, since for many receivers those are the credential.
    What is left out is shown as ***."""
    if "://" in text:
        return display_url(text)[:120]
    place = re.split(r"[/?#]", text, maxsplit=1)[0]
    mark, rest = text[len(place):len(place) + 1], text[len(place) + 1:]
    if "@" in rest and ":" in place:             # a password with one of those in it
        return "***"
    _, login, host = place.rpartition("@")
    size = mark == "/" and rest.isdigit() and len(rest) <= 3       # of a range
    return (f"{'***@' if login else ''}{host[:120]}{mark}"
            f"{rest if size else '***' if rest else ''}")


def _suggestion(text: str) -> str:
    try:
        host = urlsplit(text if "://" in text else f"//{text}").hostname or ""
        kind, value = read_entry(host) if host and host != text else ("", "")
    except ValueError:
        kind, value = "", ""
    if kind == "address":
        address = ipaddress.ip_address(value)
        if _ip_is_denied(address):
            value = f"{value}/{address.max_prefixlen}"
    if value:
        return f"; write {value}"
    return " (such as hooks.example.com, *.example.com, 203.0.113.5 or 192.168.1.50/32)"


# Redundant, auditable hard-block list. `is_global`/`is_private` etc. already
# catch these, but keeping explicit nets means the control is reviewable and
# does not silently change if a Python release revises is_global's definition.
_HARD_BLOCK_NETS = [
    ipaddress.ip_network(c) for c in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",   # RFC1918 private
        "127.0.0.0/8", "::1/128",                          # loopback
        "169.254.0.0/16", "fe80::/10",                     # link-local
        "169.254.169.254/32", "fd00:ec2::254/128",         # cloud metadata
        "0.0.0.0/8", "::/128",                             # unspecified / "this host"
        "100.64.0.0/10",                                   # carrier-grade NAT
        "fec0::/10",                                       # deprecated IPv6 site-local
    )
]


class Allowlist:
    """A set of approved webhook destinations.

    Entries are auto-classified: anything that parses as a CIDR goes to
    extra_cidrs, anything that parses as a bare IP goes to ip_literals, and the
    rest are treated as host patterns (exact FQDN or leading-wildcard *.domain).
    `http_entries` are the subset for which plain (non-TLS) http is permitted,
    in the same forms; a range there covers only a target given as an address.
    `rejected` says, one text each, which entries could not be used.
    """

    def __init__(
        self,
        hosts: Set[str],
        ip_literals: Set[str],
        extra_cidrs: List[ipaddress._BaseNetwork],
        http_hosts: Set[str],
        http_cidrs: Sequence[ipaddress._BaseNetwork] = (),
        rejected: Sequence[str] = (),
    ):
        self.hosts = hosts
        self.ip_literals = ip_literals
        self.extra_cidrs = extra_cidrs
        self.http_hosts = http_hosts
        self.http_cidrs = list(http_cidrs)
        self.rejected = list(rejected)

    def usable(self) -> int:
        """How many entries say where a webhook may send."""
        return len(self.hosts) + len(self.ip_literals) + len(self.extra_cidrs)

    def is_empty(self) -> bool:
        return not (self.hosts or self.ip_literals or self.extra_cidrs)

    @classmethod
    def from_entries(
        cls,
        entries: Sequence[str],
        http_entries: Optional[Sequence[str]] = None,
    ) -> "Allowlist":
        taken = {"host": [], "address": [], "range": []}
        http = {"host": [], "address": [], "range": []}
        rejected: List[str] = []
        for lists, given in ((taken, entries), (http, http_entries)):
            for raw in given or ():
                if raw is None or not str(raw).strip():
                    continue
                try:
                    kind, value = read_entry(raw)
                except ValueError as exc:        # left out, never guessed at
                    if str(exc) not in rejected:
                        rejected.append(str(exc))
                    continue
                lists[kind].append(value)
        return cls(set(taken["host"]), set(taken["address"]), taken["range"],
                   set(http["host"]) | set(http["address"]), http["range"], rejected)


def _unmap(ip: ipaddress._BaseAddress) -> ipaddress._BaseAddress:
    """Collapse an IPv4-mapped IPv6 address (::ffff:127.0.0.1) to its embedded
    IPv4 so it can't smuggle a blocked v4 address past a v6 'looks global' check."""
    if ip.version == 6 and getattr(ip, "ipv4_mapped", None) is not None:
        return ip.ipv4_mapped
    return ip


def _ip_is_denied(ip: ipaddress._BaseAddress) -> bool:
    """True if this address is non-global / private / loopback / etc."""
    ip = _unmap(ip)
    if (not ip.is_global) or ip.is_loopback or ip.is_link_local \
            or ip.is_private or ip.is_multicast or ip.is_reserved \
            or ip.is_unspecified or (ip.version == 6 and ip.is_site_local):
        return True
    return any(ip in net for net in _HARD_BLOCK_NETS)


def _ip_in_extra_cidrs(ip: ipaddress._BaseAddress, allowlist: Allowlist) -> bool:
    """True if the IP falls in an operator-listed extra CIDR. This is the ONLY
    way a hard-blocked (private/loopback/link-local) range becomes reachable —
    deliberately CIDR-only so a bare ip_literals entry can't punch a hole in the
    hard block (you must knowingly opt a whole range in, e.g. 192.168.1.50/32)."""
    ip = _unmap(ip)
    return any(ip in net for net in allowlist.extra_cidrs)


def _ip_literal_listed(ip: ipaddress._BaseAddress, allowlist: Allowlist) -> bool:
    """True if this exact IP is in the operator's ip_literals list. Grants a
    specific (global) IP target past the 'must be on the allow-list' gate, but
    does NOT override the hard block — that needs an extra_cidrs entry."""
    return str(_unmap(ip)) in allowlist.ip_literals


def _host_matches(host: str, patterns: Set[str]) -> bool:
    """Exact-host or strict leading-wildcard (*.domain) match. The wildcard
    matches a sub-domain of `domain` only — never `domain` itself, and never via
    substring (so '*.example.com' does NOT match 'example.com.attacker.net')."""
    if host in patterns:
        return True
    for p in patterns:
        if p.startswith("*."):
            suffix = p[1:]  # ".example.com"
            domain = p[2:]  # "example.com"
            if host.endswith(suffix) and host != domain and len(host) > len(suffix):
                return True
    return False


def _http_allowed(host: str, literal_ip: Optional[ipaddress._BaseAddress],
                  allowlist: Allowlist) -> bool:
    """Whether plain http may go to this target. A range is matched against an
    address in the URL only, never against what a name leads to."""
    if literal_ip is None:
        return _host_matches(host, allowlist.http_hosts)
    ip = _unmap(literal_ip)
    return str(ip) in allowlist.http_hosts or any(ip in net for net in allowlist.http_cidrs)


# A DNS lookup has no timeout of its own, and the macOS resolver will work
# through its full retry cycle against unresponsive nameservers. vet_url runs on
# the IWS request thread, where every tool call and every device callback in the
# plugin serialises behind it, so an uncapped lookup can freeze the lot.
RESOLVE_TIMEOUT_SECONDS = 5.0


def _resolve_with_deadline(host: str, port: int, timeout: float = RESOLVE_TIMEOUT_SECONDS):
    """getaddrinfo with a hard deadline.

    The lookup itself cannot be cancelled, so it runs on a daemon thread we stop
    waiting on. A straggler resolves into a thread nobody reads and dies with the
    process — the point is that the REQUEST thread is released on time.
    """
    import threading

    box: dict = {}

    def _worker():
        try:
            box["infos"] = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except Exception as exc:                     # gaierror and anything else
            box["error"] = exc

    t = threading.Thread(target=_worker, daemon=True,
                         name=f"egress-resolve-{host[:32]}")
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise EgressUnresolved(
            f"host {host!r} did not resolve within {timeout:.0f}s — refusing "
            f"rather than holding up the plugin"
        )
    if "error" in box:
        raise box["error"]
    return box.get("infos") or []


def vet_url(url: str, allowlist: Allowlist, resolve: bool = True,
            made_before: bool = False) -> List[ipaddress._BaseAddress]:
    """Validate a webhook URL against the allowlist and the SSRF firewall.

    Returns the list of vetted, connect-ready resolved IPs (pin the connection to
    one of these). Raises EgressDenied with a caller-safe reason on any problem.
    Call at create-time AND immediately before every delivery, then with
    made_before: a name that has turned private since it was accepted is
    EgressMoved, whichever run of the plugin accepted it.
    """
    p = urlsplit(url)

    # ── port and path: refused here rather than failing at every send ──
    try:
        p.port
    except ValueError:
        raise EgressDenied("the URL's port is not a number from 1 to 65535") from None
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in str(url)):
        # http.client refuses these at send time with an error that quotes
        # the path, which is often the receiver's key (audit E4).
        raise EgressDenied("the URL holds a space or a control character; "
                           "percent-encode it")
    try:
        (p.path + p.query).encode("ascii")
    except UnicodeEncodeError:
        raise EgressDenied("the URL's path holds characters outside ASCII; "
                           "percent-encode them") from None

    # ── scheme + credentials ──
    if p.scheme not in ("https", "http"):
        raise EgressDenied(f"scheme {p.scheme!r} not permitted (https only; http only for allow-listed hosts)")
    if p.username or p.password:
        raise EgressDenied("credentials embedded in the URL are not permitted")

    if not p.hostname:
        raise EgressDenied("URL has no host")
    # One spelling, so that a punycode or look-alike host cannot dodge an
    # exact-host allow-list entry. Refuse anything that is not a clean hostname.
    try:
        host = normal_host(p.hostname)
    except ValueError:
        host = ""
    if not host:
        raise EgressDenied(f"host {p.hostname!r} is not a valid hostname")
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    is_literal = literal_ip is not None

    # ── scheme policy for plain http ──
    if p.scheme == "http" and not _http_allowed(host, literal_ip, allowlist):
        raise EgressDenied(f"plain http to {host!r} is not permitted; use https, or add "
                           f"{host} to Plain-HTTP allow-list in {CONFIGURE}")

    name_allowed = (not is_literal) and _host_matches(host, allowlist.hosts)

    # ── resolve and vet EVERY address ──
    if is_literal:
        candidates = [literal_ip]
    else:
        port = p.port or (443 if p.scheme == "https" else 80)
        try:
            infos = _resolve_with_deadline(host, port)
        except OSError as e:             # gaierror, and a resolver out of sockets
            raise EgressUnresolved(f"host {host!r} did not resolve: {e}")
        candidates = []
        for info in infos:
            try:
                candidates.append(ipaddress.ip_address(info[4][0]))
            except ValueError:
                continue
        if not candidates:
            raise EgressUnresolved(f"host {host!r} resolved to no usable addresses")

    vetted: List[ipaddress._BaseAddress] = []
    for ip in candidates:
        cidr_allowed = _ip_in_extra_cidrs(ip, allowlist)      # the ONLY hard-block override
        listed = cidr_allowed or _ip_literal_listed(ip, allowlist)
        # Hard SSRF gate first — a non-global address is refused unless the
        # operator opted its RANGE in (extra_cidrs, not just ip_literals).
        if _ip_is_denied(ip) and not cidr_allowed:
            entry = f"{_unmap(ip)}/{_unmap(ip).max_prefixlen}"
            if made_before and not is_literal:
                raise EgressMoved(f"{host!r} now leads to {ip}, a private or reserved address, so "
                                  f"nothing was sent. If that is where it belongs, add {entry} to "
                                  f"Egress allow-list in {CONFIGURE}")
            raise EgressDenied(
                f"{'the address' if is_literal else repr(host) + ' leads to'} {ip}"
                f"{' is' if is_literal else ', which is'} private or reserved; to allow it, "
                f"add {entry} to Egress allow-list in {CONFIGURE}"
                + ("" if is_literal else ", and see that its address does not change"))
        # IP-literal targets must be explicitly listed (by IP or CIDR).
        if is_literal and not listed:
            raise EgressDenied(f"the address {ip} is not on the allow-list; add it to Egress "
                               f"allow-list in {CONFIGURE}")
        # Named targets must match a host pattern OR be an explicitly-listed IP.
        if (not is_literal) and (not name_allowed) and (not listed):
            raise EgressDenied(f"host {host!r} is not on the allow-list; add it to Egress "
                               f"allow-list in {CONFIGURE}")
        vetted.append(_unmap(ip))
    return vetted
