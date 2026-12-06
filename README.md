# pdf-link-checker

Extract the links from PDF files and check that each one works. Meant
as a pre-release check for documents you produce: run it on the PDF
before publishing, by hand or from a Makefile.

## Installation

With [pipx](https://pipx.pypa.io/), straight from the repository:

```
pipx install git+https://github.com/suominen/pdf-link-checker.git
```

This puts `pdf-link-checker` on your `PATH` in an environment of its
own, together with the packages it needs. Append `@REF` to the URL
to install a particular commit, branch or tag.

To update an existing installation to the current `main`:

```
pipx install --force git+https://github.com/suominen/pdf-link-checker.git
```

## Usage

```
pdf-link-checker [-v] [-n] [--strict] [-t SECS] [-j N] FILE.pdf...
```

Without installing, run the module directly:

```
./pdf_link_checker.py manual.pdf
```

Only problems are listed, followed by a summary line per file:

```
manual.pdf
  BROKEN  https://example.com/gone      404 Not Found        p. 3, 7
  WARN    https://example.com/portal    403 Forbidden        p. 2
  BROKEN  internal: section.9           no such destination  p. 1
  45 links (14 unique external, 31 internal): 1 warning, 2 broken
```

| Option            | Meaning                                              |
|-------------------|------------------------------------------------------|
| `-v`, `--verbose` | List every link, not only the problems.              |
| `-n`, `--offline` | No network: check internal links, list the others.   |
| `--strict`        | Treat warnings as broken.                            |
| `-t SECS`         | Give up on a request after SECS seconds (default 10). |
| `-j N`            | Check N links at a time (default 8).                 |

Exit status: 0 when nothing is broken, 1 when at least one link is
broken, 2 on a usage error or a file that cannot be read.

In a Makefile:

```make
check-links: manual.pdf
	pdf-link-checker manual.pdf
```

## What is checked

Each distinct target is checked once, however many pages link to it.

- **http and https links.** The URL is requested with HEAD, then with
  GET if HEAD did not succeed, and once more after a timeout or a
  dropped connection. Redirects are followed. A permanent redirect
  (301, 308) is not an error, but `-v` shows where the link now
  leads so that the document can be updated. A redirect to anything
  but http or https is broken. Fragments (`#anchor`) are not
  verified. A `user:password@` in the URL is sent as Basic
  credentials. Proxy settings in the environment (`https_proxy` and
  friends) are honoured.
- **mailto links.** Every recipient must be a well-formed address
  whose domain has an MX record, or failing that an address record.
  A domain that publishes a null MX (RFC 7505) is broken, and so is
  one whose DNS lookup fails. A mailto link with no recipient is a
  warning. No mail is sent and no mailbox is probed. Without
  dnspython the domain is only checked to resolve. Quoted local
  parts and address literals (`x@[192.0.2.1]`) are not understood
  and are reported as invalid.
- **Internal links.** The destination must exist and lead to a page
  of the same document.
- **URLs in the page text.** A URL that is written out but not
  clickable is checked too, and marked `(text)`. A long URL that
  wraps over two lines is seen only up to the line break, so a
  broken `(text)` entry may be a truncated one. Text that is the
  beginning of a clickable link on the same page is taken to be that
  link's visible text and is not reported separately.

Links to other files (`GoToR`, `Launch`), other URI schemes (`ftp:`,
`tel:`) and relative URIs are listed with `-v` as `SKIP` and never
fail the check. Bookmarks (the outline) are not checked.

## Statuses

- `OK` — works.
- `WARN` — the server answered 401, 403, 429 or 999. Sites that
  turn away automated requests answer like this for pages that work
  in a browser, so these do not fail the check unless `--strict` is
  given. Open them by hand.
- `BROKEN` — any other error status, a DNS or TLS failure, a refused
  connection, a timeout, an empty link, a missing destination, or a
  mail domain that cannot receive mail.
- `SKIP` — not checked.

Requests identify themselves as `pdf-link-checker/VERSION`.

Internationalised host names are converted with Python's built-in
IDNA 2003 codec, which maps a few characters differently from what
browsers do today (`ß` becomes `ss`). A link to such a host is
checked against the mapped name.

## Warning: untrusted documents

Do not run the checker with network access on a PDF you do not
trust. It requests every link in the document from the machine and
network it runs on, so whoever wrote the document chooses where
those requests go:

- Links may point at `localhost`, at hosts on your internal network,
  or at a cloud metadata address. Only HEAD and GET are sent and
  only the status and any redirect target are reported, but that is
  enough to probe what exists behind your firewall, and some
  internal services act on a plain GET.
- Redirects are followed, so a harmless-looking public URL can lead
  to an internal one.
- Every server contacted learns your address and that the document
  was checked; a link unique to one copy of a document identifies
  that copy. Mail-domain lookups reach the domain's DNS servers the
  same way.

For a document from somebody else, use `-n`, which makes no network
requests at all, and read the `-n -v` listing before deciding to
check it online. The file is still parsed, and a hostile PDF can
make that slow or memory-hungry.

Control characters in link targets, destination names and server
replies are printed as escapes (`\x1b`), so a document cannot drive
the terminal through the report.

## Requirements

Python 3.9 or later, [pypdf](https://pypi.org/project/pypdf/) and
[dnspython](https://pypi.org/project/dnspython/) (Debian:
`python3-pypdf`, `python3-dnspython`).

## Tests

```
python3 -m unittest discover -s tests
```

The tests build their own PDFs and talk only to a server they start
on 127.0.0.1.

## License

BSD 2-Clause; see [LICENSE](LICENSE).
