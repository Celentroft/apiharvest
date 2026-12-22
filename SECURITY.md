# Security policy

## What counts as a security issue

apiharvest reads captures that hold secrets. The main risk is a captured value leaking into
an output. Report it privately if apiharvest writes any of these to a spec, a report or the
terminal:

- a token, cookie, API key or password;
- personal data such as an email address, a name or an id taken from a real capture;
- a request or response body, or a header value.

So is a generated client that runs anything taken from a capture, or that sends credentials to
a host the capture did not send them to; and a `verify` run that sends a write.

Crashes or hangs on a crafted HAR file are also in scope.

## How to report

Use GitHub's private vulnerability reporting: open the repository's **Security** tab, then
**Report a vulnerability**. Do not open a public issue, and do not attach a real capture.
Describe the input with fake values, or send a minimal synthetic HAR.

You should get an answer within a week. Fixes ship in a patch release, credited to you
unless you prefer otherwise.

## Supported versions

Only the latest release gets security fixes.
