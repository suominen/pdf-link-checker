# TODO

## `--public-only`: refuse links to non-public addresses

Makes it safe to check an untrusted PDF online; see "Warning:
untrusted documents" in [README.md](README.md) for what can go wrong
today.

- [ ] Add `--public-only`. With it, an http(s) link is not requested
  when its host is, or resolves to, a loopback, private (RFC 1918),
  link-local (including 169.254.169.254), carrier-grade NAT,
  unique-local or otherwise non-global address, IPv4 or IPv6
  (`ipaddress.ip_address(...).is_global` covers these, including
  IPv4-mapped IPv6).
- [ ] Check the address after DNS resolution and connect to the
  address that was checked, not to the name again; otherwise a
  second lookup can return something else (DNS rebinding). This
  needs a connection class under `urllib` (`check_http` in
  `pdf_link_checker.py` builds its opener per call, so a handler
  can be added there).
- [ ] Apply the same check to every redirect target; `_Redirects`
  already sees each one.
- [ ] Decide what a proxy from the environment means: the proxy does
  the resolving, so the address cannot be checked. Either bypass the
  proxy or refuse to run with both.
- [ ] Decide the status of a refused link (`SKIP` so it never fails
  the check, or `WARN`) and say so in the README.
- [ ] Decide whether the option should also stop sending
  `user:password@` credentials and skip mail-domain DNS lookups.
- [ ] Tests: literal addresses of each class, a name resolving to a
  private address (fake resolver), a public URL redirecting to
  127.0.0.1, and that no connection is attempted in each case.
- [ ] Once it lands, point the README warning at the option.
