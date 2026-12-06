#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause
"""Extract the links from PDF files and check that each one works.

Checked: http(s) links, mailto links (the domain must accept mail),
internal links (the destination must exist), and URLs that appear
only in the page text.  See README.md.
"""

import argparse
import base64
import concurrent.futures
import http
import http.client
import os
import re
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
)

__version__ = "0.1.0"

PROG = "pdf-link-checker"
USER_AGENT = "%s/%s" % (PROG, __version__)

OK = "OK"
WARN = "WARN"
BROKEN = "BROKEN"
SKIP = "SKIP"


@dataclass(frozen=True, eq=False)  # two links are never "the same link"
class Link:
    kind: str  # "uri", "internal" or "other"
    target: str  # the URI, or a label for the destination or action
    page: int  # 1-based page the link is on
    source: str = "annot"  # "annot" (clickable) or "text" (page text only)
    dest: object = None  # internal: the raw destination


@dataclass(frozen=True)
class Result:
    status: str
    detail: str = ""


# --------------------------------------------------------------------
# Extraction

# A URL in running text ends at white space, at ASCII characters that
# cannot be in a URL, and at typographic quotes, dashes and ellipses.
_TEXT_URL = re.compile(
    r"""(?:https?://|www\.[\w-]+\.)"""
    r"""[^\s<>"{}|\\^`\u00ab\u00bb\u2013\u2014\u2018-\u201f\u2026\u2039\u203a]+""",
    re.IGNORECASE,
)
_HTTP_PREFIX = re.compile(r"^https?://", re.IGNORECASE)
_CLOSERS = {")": "(", "]": "[", "}": "{"}


def _resolve(obj):
    return obj.get_object() if isinstance(obj, IndirectObject) else obj


def _text(obj):
    """A PDF name, text string or byte string as str."""
    obj = _resolve(obj)
    if isinstance(obj, bytes):
        try:
            return obj.decode("utf-8")
        except UnicodeDecodeError:
            return obj.decode("latin-1")
    return str(obj)


def _raw_first(array):
    """First array element without following an indirect reference."""
    return list.__getitem__(array, 0) if len(array) else None


def _dest_label(dest, page_numbers):
    if isinstance(dest, ArrayObject):
        first = _raw_first(dest)
        if isinstance(first, IndirectObject) and first.idnum in page_numbers:
            return "page %d" % page_numbers[first.idnum]
        return "explicit destination"
    if isinstance(dest, (str, bytes)):
        name = _text(dest)
        return name[1:] if name.startswith("/") else name
    return "malformed destination"


def _action_label(action):
    label = _text(action.get("/S", "unknown")).lstrip("/") + " action"
    spec = _resolve(action.get("/F"))
    if isinstance(spec, DictionaryObject):
        spec = _resolve(spec.get("/UF", spec.get("/F")))
    if isinstance(spec, (str, bytes)):
        label += ": " + _text(spec)
    return label


def _annotation_link(annot, number, page_numbers):
    action = _resolve(annot.get("/A"))
    if isinstance(action, DictionaryObject):
        kind = _resolve(action.get("/S"))
        if kind == "/URI":
            uri = _text(action.get("/URI", "")).strip()
            return Link("uri", uri, number)
        if kind == "/GoTo":
            dest = _resolve(action.get("/D"))
            return Link(
                "internal", _dest_label(dest, page_numbers), number, dest=dest
            )
        return Link("other", _action_label(action), number)
    if "/Dest" in annot:
        dest = _resolve(annot["/Dest"])
        return Link(
            "internal", _dest_label(dest, page_numbers), number, dest=dest
        )
    return None


def _trim_url(url):
    while url:
        last = url[-1]
        if last in ".,;:!?'\"*":
            url = url[:-1]
        elif not last.isascii() and not last.isalpha():
            url = url[:-1]  # a footnote mark or other symbol
        elif last in _CLOSERS and url.count(last) > url.count(_CLOSERS[last]):
            url = url[:-1]
        else:
            break
    return url


def text_urls(text):
    """URLs written out in a piece of text, in order, without repeats."""
    found = []
    for match in _TEXT_URL.finditer(text):
        url = _trim_url(match.group())
        if _HTTP_PREFIX.sub("", url) and url not in found:
            found.append(url)
    return found


def _comparable(url):
    return _HTTP_PREFIX.sub("", url).lower().rstrip("/")


def extract_links(reader, warn=None):
    """Return every link in the document as a list of Link.

    A URL in the page text is reported (source "text") unless a link
    annotation on the same page already points to it, or to something
    it is the beginning of: the visible text of a link that wraps
    over two lines.
    """
    page_numbers = {}
    for number, page in enumerate(reader.pages, 1):
        ref = page.indirect_reference
        if ref is not None:
            page_numbers[ref.idnum] = number

    links = []
    for number, page in enumerate(reader.pages, 1):
        on_page = []
        annots = _resolve(page.get("/Annots"))
        for annot in annots if isinstance(annots, ArrayObject) else []:
            annot = _resolve(annot)
            if not isinstance(annot, DictionaryObject):
                continue
            if _resolve(annot.get("/Subtype")) != "/Link":
                continue
            link = _annotation_link(annot, number, page_numbers)
            if link is not None:
                on_page.append(link)
        links.extend(on_page)

        try:
            text = page.extract_text() or ""
        except Exception as e:  # pypdf raises all sorts on odd content
            if warn:
                warn("page %d: cannot extract text: %s" % (number, e))
            continue
        clickable = [_comparable(l.target) for l in on_page if l.kind == "uri"]
        for url in text_urls(text):
            mine = _comparable(url)
            if not any(c.startswith(mine) for c in clickable):
                links.append(Link("uri", url, number, source="text"))
    return links


# --------------------------------------------------------------------
# Internal links


def _name_key(name):
    """A destination name in comparable form.  A name tree is keyed by
    strings and the catalog's /Dests by names; both become bytes, so
    that a link finds its destination however either was written."""
    name = _resolve(name)
    if isinstance(name, NameObject):
        return str(name)[1:].encode("utf-8")
    if isinstance(name, bytes):
        return bytes(name)
    original = getattr(name, "original_bytes", None)
    if isinstance(original, bytes):
        return original
    return str(name).encode("utf-8")


def _named_destinations(reader):
    """Every named destination as {key: raw value}.

    pypdf's own reader.named_destinations is not used: it gives up on
    the whole document at one malformed entry, drops byte-string
    names, and ignores the name tree when /Dests also exists.
    """
    found = {}
    catalog = _resolve(reader.trailer["/Root"])
    old = _resolve(catalog.get("/Dests"))
    if isinstance(old, DictionaryObject):
        for key, value in old.items():
            found[_name_key(NameObject(key))] = value

    names = _resolve(catalog.get("/Names"))
    if not isinstance(names, DictionaryObject):
        return found
    nodes, seen = [names.get("/Dests")], set()
    while nodes:
        node = nodes.pop()
        if isinstance(node, IndirectObject):
            if node.idnum in seen:
                continue  # a loop in a damaged tree
            seen.add(node.idnum)
        node = _resolve(node)
        if not isinstance(node, DictionaryObject):
            continue
        pairs = _resolve(node.get("/Names"))
        if isinstance(pairs, ArrayObject):
            items = list(pairs)
            for key, value in zip(items[0::2], items[1::2]):
                key = _resolve(key)
                if isinstance(key, (str, bytes)):
                    found.setdefault(_name_key(key), value)
        kids = _resolve(node.get("/Kids"))
        if isinstance(kids, ArrayObject):
            nodes.extend(list(kids))
    return found


class Destinations:
    """What an internal link in a document can legitimately point at."""

    def __init__(self, reader, warn=None):
        self.pages = {}
        for number, page in enumerate(reader.pages, 1):
            ref = page.indirect_reference
            if ref is not None:
                self.pages[ref.idnum] = number
        try:
            self.named = _named_destinations(reader)
        except Exception as e:  # damaged beyond walking
            self.named = {}
            if warn:
                warn("cannot read the named destinations: %s" % e)

    def _target(self, dest):
        """Check an explicit destination: [page /Fit ...]."""
        if not isinstance(dest, ArrayObject) or not len(dest):
            return Result(BROKEN, "malformed destination")
        ref = _raw_first(dest)
        if isinstance(ref, IndirectObject) and ref.idnum in self.pages:
            return Result(OK, "page %d" % self.pages[ref.idnum])
        return Result(BROKEN, "target is not a page of this document")

    def check(self, dest):
        dest = _resolve(dest)
        if isinstance(dest, (str, bytes)):
            key = _name_key(dest)
            if key not in self.named:
                return Result(BROKEN, "no such destination")
            dest = _resolve(self.named[key])
            if isinstance(dest, DictionaryObject):
                dest = _resolve(dest.get("/D"))
        return self._target(dest)


def check_internal(reader, dest, destinations=None):
    return (destinations or Destinations(reader)).check(dest)


# --------------------------------------------------------------------
# HTTP

# The server answered, but not to a robot (999 is LinkedIn's version).
_REFUSING = (401, 403, 429, 999)
_URL_SAFE = "!#$%&'()*+,/:;=?@[]~"


class _LeavesTheWeb(ValueError):
    """A redirect to something other than http(s)."""


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.codes = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            raise _LeavesTheWeb(scheme)  # urllib would go and fetch ftp:
        self.codes.append(code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _requestable(url):
    """Return (url, credentials) in the form urllib can send: IDN host
    in ASCII, unsafe characters percent-encoded, no fragment, and any
    user:password@ taken out of the host.  Raises ValueError."""
    parts = urllib.parse.urlsplit(url)
    host, port = parts.hostname or "", parts.port
    if not host:
        raise ValueError("no host")
    if not host.isascii():
        host = host.encode("idna").decode("ascii")
    if ":" in host:
        host = "[%s]" % host
    if port is not None:
        host += ":%d" % port
    credentials = None
    if parts.username is not None:
        credentials = "%s:%s" % (
            urllib.parse.unquote(parts.username),
            urllib.parse.unquote(parts.password or ""),
        )
    rest = [urllib.parse.quote(p, safe=_URL_SAFE) for p in parts[2:4]]
    url = urllib.parse.urlunsplit((parts.scheme, host, rest[0], rest[1], ""))
    return url, credentials


def _phrase(code, fallback=""):
    try:
        return "%d %s" % (code, http.HTTPStatus(code).phrase)
    except ValueError:
        return ("%d %s" % (code, fallback)).strip()


def _classify(exc):
    """Map a failed request to (kind, Result); kind says what to do next:
    "http" = the server answered with an error status, "transient" =
    worth one more try, "fatal" = no point asking again."""
    if isinstance(exc, urllib.error.HTTPError):
        if 300 <= exc.code < 400:
            return "http", Result(
                BROKEN, "%d redirect cannot be followed" % exc.code
            )
        status = WARN if exc.code in _REFUSING else BROKEN
        return "http", Result(status, _phrase(exc.code, str(exc.reason)))
    if isinstance(exc, _LeavesTheWeb):
        return "fatal", Result(BROKEN, "redirects to %s: URL" % exc)
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, BaseException):
            return _classify(exc.reason)
        return "fatal", Result(BROKEN, str(exc.reason))
    if isinstance(exc, socket.gaierror):
        return "fatal", Result(BROKEN, "DNS lookup failed")
    if isinstance(exc, TimeoutError):
        return "transient", Result(BROKEN, "timed out")
    if isinstance(exc, ssl.SSLError):
        why = (
            getattr(exc, "verify_message", None)
            or getattr(exc, "reason", None)
            or exc.strerror
            or str(exc)
        )
        return "fatal", Result(BROKEN, "TLS error: %s" % why)
    if isinstance(exc, ConnectionRefusedError):
        return "fatal", Result(BROKEN, "connection refused")
    if isinstance(exc, ConnectionError):
        return "transient", Result(BROKEN, "connection reset")
    if isinstance(exc, http.client.InvalidURL):
        return "fatal", Result(BROKEN, "invalid URL")
    if isinstance(exc, http.client.HTTPException):
        return "transient", Result(BROKEN, "bad HTTP response")
    if isinstance(exc, OSError):
        return "fatal", Result(BROKEN, exc.strerror or str(exc))
    return "fatal", Result(BROKEN, "invalid URL")


def check_http(url, timeout=10.0, opener=None):
    """Request url: HEAD first, GET when HEAD is not answered with
    success, and GET once more after a timeout or a dropped connection.

    opener(request, timeout) replaces the network in tests.
    """
    redirects = _Redirects()
    if opener is None:
        director = urllib.request.build_opener(redirects)

        def opener(request, timeout):
            return director.open(request, timeout=timeout)

    def attempt(method):
        del redirects.codes[:]
        try:
            target, credentials = _requestable(url)
            request = urllib.request.Request(
                target,
                method=method,
                headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
            )
            if credentials is not None:
                # Unredirected: not passed on to wherever a redirect leads.
                request.add_unredirected_header(
                    "Authorization",
                    "Basic "
                    + base64.b64encode(credentials.encode("utf-8")).decode(),
                )
            with opener(request, timeout) as response:
                detail = _phrase(response.status)
                if redirects.codes and redirects.codes[0] in (301, 308):
                    detail += ", moved permanently to " + response.geturl()
                return "ok", Result(OK, detail)
        except (OSError, http.client.HTTPException, ValueError) as e:
            return _classify(e)

    kind, result = attempt("HEAD")
    if kind in ("ok", "fatal"):
        return result
    kind, result = attempt("GET")
    if kind == "transient":
        kind, result = attempt("GET")
    return result


# --------------------------------------------------------------------
# mailto

_LOCAL_PART = re.compile(r"^[^\s@<>,;]+$")
_DOMAIN_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$")

try:
    import dns.exception
    import dns.resolver
except ImportError:  # pragma: no cover - depends on the installation
    dns = None


def mail_domain_status(domain, timeout=10.0):
    """Can domain receive mail?  Returns "mx", "addr" (no MX but an
    address record, which SMTP falls back to), "nullmx" (RFC 7505:
    explicitly none), "none", or "unverified" (resolves, but MX could
    not be looked at because dnspython is missing).  Raises LookupError
    when DNS gave no usable answer."""
    if dns is None:
        try:
            socket.getaddrinfo(domain, 25, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            if e.errno == socket.EAI_AGAIN:
                raise LookupError(str(e))
            return "none"
        return "unverified"

    def has(rdtype):
        try:
            return list(dns.resolver.resolve(domain, rdtype, lifetime=timeout))
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
            return []
        except dns.exception.DNSException as e:
            raise LookupError(str(e) or type(e).__name__)

    records = has("MX")
    if records:
        if all(str(r.exchange) == "." for r in records):
            return "nullmx"
        return "mx"
    if has("A") or has("AAAA"):
        return "addr"
    return "none"


def _recipients(uri):
    rest = uri.split(":", 1)[1] if ":" in uri else ""
    to, _, query = rest.partition("#")[0].partition("?")
    fields = [to]
    for pair in query.split("&"):
        key, _, value = pair.partition("=")
        if key.lower() in ("to", "cc", "bcc"):
            fields.append(value)
    return [
        urllib.parse.unquote(part).strip()
        for f in fields
        for part in f.split(",")
        if part.strip()
    ]


def _mail_domain(address):
    """The address's domain in lookup form, or None if it is malformed."""
    local, at, domain = address.rpartition("@")
    if not at or not _LOCAL_PART.match(local):
        return None
    domain = domain.rstrip(".").lower()
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    labels = domain.split(".")
    if len(labels) < 2 or not all(_DOMAIN_LABEL.match(l) for l in labels):
        return None
    return domain


def check_mailto(uri, resolver=None, timeout=10.0):
    """Check the syntax of every recipient and that its domain can
    receive mail.  No mail is sent and no mailbox is probed."""
    if resolver is None:

        def resolver(domain):
            return mail_domain_status(domain, timeout)

    addresses = _recipients(uri)
    if not addresses:
        # Valid (RFC 6068), but an odd thing to publish.
        return Result(WARN, "no recipient")
    if addresses[0].startswith("//"):
        return Result(BROKEN, "invalid address %r" % addresses[0])
    domains = []
    for address in addresses:
        domain = _mail_domain(address)
        if domain is None:
            return Result(BROKEN, "invalid address %r" % address)
        if domain not in domains:
            domains.append(domain)

    notes = []
    for domain in domains:
        try:
            status = resolver(domain)
        except LookupError:
            return Result(BROKEN, "DNS lookup failed for %s" % domain)
        if status == "none":
            return Result(BROKEN, "%s has no MX or address record" % domain)
        if status == "nullmx":
            return Result(BROKEN, "%s accepts no mail (null MX)" % domain)
        if status == "addr":
            notes.append("%s has no MX, only an address record" % domain)
        elif status == "unverified":
            notes.append("%s resolves; MX not checked" % domain)
    return Result(OK, "; ".join(notes) or "domain has MX")


# --------------------------------------------------------------------
# Dispatch

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")


def check_uri(uri, timeout=10.0):
    if not uri:
        return Result(BROKEN, "empty URI")
    if uri.lower().startswith("www."):
        return check_http("http://" + uri, timeout)
    match = _SCHEME.match(uri)
    if not match:
        return Result(SKIP, "relative URI, not checked")
    scheme = match.group(1).lower()
    if scheme in ("http", "https"):
        return check_http(uri, timeout)
    if scheme == "mailto":
        return check_mailto(uri, timeout=timeout)
    return Result(SKIP, "%s: not checked" % scheme)


# --------------------------------------------------------------------
# Report


def _pages(numbers):
    """[1, 2, 3, 5] -> "p. 1-3, 5"."""
    numbers = sorted(set(numbers))
    runs, start = [], 0
    for i in range(1, len(numbers) + 1):
        if i == len(numbers) or numbers[i] != numbers[i - 1] + 1:
            run = numbers[start:i]
            if len(run) > 2:
                runs.append("%d-%d" % (run[0], run[-1]))
            else:
                runs.extend(str(n) for n in run)
            start = i
    return "p. " + ", ".join(runs)


def _printable(text):
    """text with everything a terminal could act on written as an
    escape: link targets, destination names and server replies are
    not ours, and must not be able to move the cursor, recolour the
    screen, reorder text or fake a line of the report."""
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii")
        for c in text
    )


def _plural(count, noun):
    return "%d %s%s" % (count, noun, "" if count == 1 else "s")


def report(path, links, results, verbose, out):
    """Print the report for one file.  results maps each Link to its
    Result.  Returns the number of (warning, broken) targets."""
    rows = {}
    for link in links:
        result = results[link]
        key = (link.kind, link.target, result)
        rows.setdefault(key, []).append(link)

    lines = []
    counts = {OK: 0, WARN: 0, BROKEN: 0, SKIP: 0}
    for (kind, target, result), group in rows.items():
        counts[result.status] += 1
        if result.status in (OK, SKIP) and not verbose:
            continue
        label = target or "(empty)"
        if kind == "internal":
            label = "internal: " + label
        elif all(l.source == "text" for l in group):
            label += " (text)"
        pages = [l.page for l in group]
        lines.append(
            (min(pages), _printable(label), result, _pages(pages))
        )

    out.write("%s\n" % _printable(path))
    width = min(max((len(l[1]) for l in lines), default=0), 60)
    for _, label, result, pages in sorted(lines, key=lambda l: l[:2]):
        out.write(
            "  %-6s  %-*s  %s  %s\n"
            % (result.status, width, label, _printable(result.detail), pages)
        )

    external = len({l.target for l in links if l.kind == "uri"})
    internal = sum(1 for l in links if l.kind == "internal")
    summary = "  %s (%d unique external, %d internal): %s, %d broken" % (
        _plural(len(links), "link"),
        external,
        internal,
        _plural(counts[WARN], "warning"),
        counts[BROKEN],
    )
    if counts[SKIP]:
        summary += ", %d not checked" % counts[SKIP]
    out.write(summary + "\n")
    return counts[WARN], counts[BROKEN]


# --------------------------------------------------------------------
# Command line


def _positive(convert):
    def parse(text):
        value = convert(text)
        if value <= 0:
            raise argparse.ArgumentTypeError("must be greater than zero")
        return value

    parse.__name__ = convert.__name__
    return parse


def _parser():
    p = argparse.ArgumentParser(
        prog=PROG,
        description="Extract the links from PDF files and check each one.",
        epilog="Exit status: 0 no broken links, 1 broken links found, "
        "2 usage error or unreadable file.",
    )
    p.add_argument("files", nargs="+", metavar="FILE.pdf")
    p.add_argument(
        "-v", "--verbose", action="store_true", help="list every link"
    )
    p.add_argument(
        "-n",
        "--offline",
        action="store_true",
        help="no network: check internal links, only list the others",
    )
    p.add_argument(
        "--strict", action="store_true", help="treat warnings as broken"
    )
    p.add_argument(
        "-t",
        "--timeout",
        type=_positive(float),
        default=10.0,
        metavar="SECS",
        help="give up on a request after SECS seconds (default 10)",
    )
    p.add_argument(
        "-j",
        "--jobs",
        type=_positive(int),
        default=8,
        metavar="N",
        help="check N links at a time (default 8)",
    )
    p.add_argument("--version", action="version", version=USER_AGENT)
    return p


def _read(path, warn):
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("encrypted, password needed")
    links = extract_links(reader, warn)
    destinations = Destinations(reader, warn)
    results = {
        l: destinations.check(l.dest) for l in links if l.kind == "internal"
    }
    for link in links:
        if link.kind == "other":
            results[link] = Result(SKIP, "not checked")
    return links, results


def _check_external(targets, timeout, jobs):
    def check(target):
        try:
            return check_uri(target, timeout=timeout)
        except Exception as e:  # one odd link must not stop the run
            return Result(BROKEN, "check failed: %r" % e)

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        return dict(zip(targets, pool.map(check, targets)))


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        status = _run(args)
        sys.stdout.flush()
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # The reader of our output went away (| head).  Point stdout
        # somewhere harmless so that the exit-time flush stays quiet.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    return status


def _run(args):
    status = 0
    documents = []
    for path in args.files:

        def warn(message, path=path):
            sys.stderr.write(
                "%s: %s\n" % (PROG, _printable("%s: %s" % (path, message)))
            )

        try:
            documents.append((path,) + _read(path, warn))
        except Exception as e:  # pypdf raises many types on bad input
            warn(str(e) or type(e).__name__)
            status = 2

    targets = []
    for _, links, _ in documents:
        for link in links:
            if link.kind == "uri" and link.target not in targets:
                targets.append(link.target)
    if args.offline:
        checked = {t: Result(SKIP, "offline, not checked") for t in targets}
    else:
        checked = _check_external(targets, args.timeout, args.jobs)

    for path, links, results in documents:
        for link in links:
            if link.kind == "uri":
                results[link] = checked[link.target]
        warnings, broken = report(
            path, links, results, args.verbose, sys.stdout
        )
        if (broken or (args.strict and warnings)) and status == 0:
            status = 1
    if dns is None and not args.offline:
        sys.stderr.write(
            "%s: dnspython not installed: mail domains were only checked "
            "to resolve, not for MX records\n" % PROG
        )
    return status


if __name__ == "__main__":
    sys.exit(main())
