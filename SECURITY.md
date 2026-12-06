# Security policy

## Supported versions

Security fixes go into the latest release. There is one supported line at a
time.

## Reporting a vulnerability

Please report privately, through GitHub's
[private vulnerability reporting](https://github.com/lodge-data/lodge-mutation-gate/security/advisories/new)
for this repository. Include what you ran, what you expected, and what
happened. We acknowledge reports within three working days and agree a
disclosure date with you once a fix is ready.

The gate runs the test commands from your configuration through a shell, at
the trust level of typing them yourself. Run it only on configuration you
trust, as you would `make` or `npm test`.

Reports about restoring files (a mutant left on disk after anything other
than SIGKILL) and about commands run other than the configured ones are in
scope.
