# Built-in Trivy ignore policy, passed to every `trivy image` scan with --ignore-policy.
package trivy

import rego.v1

default ignore := false

# linux-libc-dev holds kernel headers for compiling userspace code. Ubuntu files every kernel CVE
# against the `linux` source package, so Trivy reports them all here, but a container runs the
# host's kernel, never this one. It is a libc6-dev dependency, so images with a compiler keep it.
ignore if input.PkgName == "linux-libc-dev"
