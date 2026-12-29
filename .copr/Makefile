.PHONY: srpm

srpm:
	@set -eu; \
	test -n "$(outdir)"; \
	if ! command -v git >/dev/null || ! command -v gzip >/dev/null || ! command -v rpmbuild >/dev/null; then \
		dnf install -y --setopt=install_weak_deps=False git gzip rpm-build; \
	fi; \
	version=$$(rpmspec --query --srpm --queryformat '%{VERSION}' "$(spec)"); \
	sources=$$(mktemp -d); \
	archive="$$sources/aws-connect-$$version.tar.gz"; \
	trap 'rm -f -- "$$archive"; rmdir -- "$$sources"' EXIT; \
	git -c safe.directory="$$PWD" archive --format=tar.gz \
		--prefix="aws-connect-$$version/" --output="$$archive" HEAD; \
	mkdir -p -- "$(outdir)"; \
	rpmbuild -bs --nodeps --define "_sourcedir $$sources" \
		--define "_srcrpmdir $(outdir)" "$(spec)"
