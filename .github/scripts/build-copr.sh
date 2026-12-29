#!/usr/bin/env bash
set -euo pipefail

rpm_pattern='aws-connect-[0-9]+\.[0-9]+\.[0-9]+-[0-9]+\.fc44\.src\.rpm'
case "${GITHUB_REF_NAME:-}" in
  test)
    project=nyxaidios/AWS-Connect-test
    shopt -s nullglob
    sources=(copr-rpms/SRPMS/*.src.rpm)
    if [[ "${#sources[@]}" -ne 1 || ! -f "${sources[0]}" || ! -s "${sources[0]}" ||
          ! "${sources[0]##*/}" =~ ^${rpm_pattern}$ ]]; then
      echo "::error::Expected one nonempty Fedora 44 source RPM in the tested artifacts."
      exit 1
    fi
    source="${sources[0]}"
    ;;
  main)
    project=nyxaidios/AWS-Connect
    release_prefix='https://github\.com/NyxAidios/AWS-Connect/releases/download/v[0-9]+\.[0-9]+\.[0-9]+'
    source="${STABLE_SOURCE:-}"
    if [[ ! "$source" =~ ^${release_prefix}/${rpm_pattern}$ ]]; then
      echo "::error::Expected a Fedora 44 source RPM from this repository's stable GitHub release."
      exit 1
    fi
    ;;
  *)
    echo "::error::Copr publication requires the test or main branch."
    exit 1
    ;;
esac

if [[ -z "${COPR_CONFIG:-}" ]]; then
  echo "::error::Set the COPR_CONFIG secret in this job's GitHub environment."
  exit 1
fi
config=$(mktemp)
trap 'rm -f -- "$config"' EXIT
printf '%s\n' "$COPR_CONFIG" > "$config"
unset COPR_CONFIG

printf 'Copr project: [%s](https://copr.fedorainfracloud.org/coprs/%s/)\n' \
  "$project" "$project" >> "$GITHUB_STEP_SUMMARY"
copr-cli --config "$config" --no-color build \
  --enable-net off --timeout 3600 \
  --chroot fedora-44-x86_64 --chroot fedora-45-x86_64 \
  "$project" "$source"
