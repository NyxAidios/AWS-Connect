#!/usr/bin/env bash
set -euo pipefail

chroots=(--chroot fedora-44-x86_64 --chroot fedora-45-x86_64)
case "${GITHUB_REF_NAME:-}" in
  test)
    project=nyxaidios/AWS-Connect-test
    chroots+=(--chroot fedora-rawhide-x86_64)
    ;;
  main) project=nyxaidios/AWS-Connect ;;
  *)
    echo "::error::Copr publication requires the test or main branch."
    exit 1
    ;;
esac

source_sha="${COPR_SOURCE_SHA:-}"
if [[ ! "$source_sha" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
  echo "::error::Copr publication requires the exact source commit SHA."
  exit 1
fi

if [[ -z "${COPR_CONFIG:-}" ]]; then
  echo "::error::Set the COPR_CONFIG secret in this job's GitHub environment."
  exit 1
fi
config=$(mktemp)
trap 'rm -f -- "$config"' EXIT
printf '%s\n' "$COPR_CONFIG" > "$config"
unset COPR_CONFIG

printf 'Copr project: [%s](https://copr.fedorainfracloud.org/coprs/%s/), source commit %s\n' \
  "$project" "$project" "$source_sha" >> "$GITHUB_STEP_SUMMARY"
copr-cli --config "$config" --no-color buildscm \
  --clone-url https://github.com/NyxAidios/AWS-Connect.git \
  --commit "$source_sha" --spec aws-connect.spec --method make_srpm \
  --enable-net off --timeout 3600 \
  "${chroots[@]}" \
  "$project"
