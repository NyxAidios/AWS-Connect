# Publish Ubuntu packages to Launchpad

The test and stable PPAs each serve Ubuntu 24.04 LTS (`noble`), 26.04 LTS
(`resolute`), and 26.10 (`stonking`). You do not need an Ubuntu machine for
this setup. Launchpad builds the DEBs from signed source; GitHub does not
build or distribute the binaries.

| Merge | Public PPA | GitHub environment |
|---|---|---|
| `dev` → `test` | `ppa:nyxaidios/aws-connect-test` | `ppa-test`, `test` branch only |
| `test` → `main` | `ppa:nyxaidios/aws-connect` | `ppa-stable`, `main` branch only |

## 1. Create the two archives

1. Sign in at [Launchpad](https://launchpad.net/~nyxaidios) as `nyxaidios`.
1. On your profile, choose **Create a new PPA**. Set **URL name** to
   `aws-connect-test` and **Display name** to **AWS Connect Test**.
1. Read and accept the PPA terms and click **Activate**. Repeat with URL name
   `aws-connect` and display name **AWS Connect**.
1. Leave both archives **Enabled** and **Publish** on. The default amd64
   builder is enough to build the architecture-independent package. You do not
   need extra PPAs, dependencies on another PPA, or a webhook.

If Launchpad asks you to register an OpenPGP key first, complete the next
section and then return here. See [Launchpad's PPA creation guide](https://ubuntu.com/docs/launchpad/user/how-to/packaging/create-ppa/).

## 2. Register a dedicated upload key

1. In a terminal on Fedora, run `gpg --full-generate-key`. Choose **RSA and
   RSA** (signing and encryption), 3072 bits, and an expiry such as one year.
   Use a new identity such as **AWS Connect PPA**, an email address verified
   on Launchpad, and a strong passphrase. The address appears in public
   package metadata; use a project address if you prefer.
1. Run `gpg --list-secret-keys --fingerprint "AWS Connect PPA"` and copy the
   full primary fingerprint without spaces. Publish **only the public key**:

   ```bash
   read -rp "PPA key fingerprint: " fingerprint
   gpg --keyserver hkps://keyserver.ubuntu.com --send-keys "$fingerprint"
   ```

1. Open [Change your OpenPGP keys](https://launchpad.net/~nyxaidios/+editpgpkeys),
   enter the fingerprint, and request confirmation.
1. Launchpad sends an encrypted email. If your mail client cannot decrypt it,
   save the armored `BEGIN PGP MESSAGE` through `END PGP MESSAGE` block
   locally, then run `gpg --decrypt launchpad-confirmation.asc`. Open the
   confirmation link while signed in and confirm the key.

Use this key only for PPA uploads. Do not upload a personal Git signing key or
share a private key, passphrase, or confirmation link in chat or in Git.

## 3. Add the GitHub environment credentials

1. Check that `gh api user --jq .login` returns `NyxAidios`. Under
   [GitHub Settings → Environments](https://github.com/NyxAidios/AWS-Connect/settings/environments),
   verify that `ppa-test` allows only the `test` branch and `ppa-stable` only
   `main`. Do not authorize PR merge refs or set these secrets repository-wide.
1. On Fedora, enter the dedicated upload key into both environments using
   `gh`. This exports the key directly to the environment secret without
   displaying it or saving an export file. Run the block in Bash:

   ```bash
   (
     set -euo pipefail
     test "$(gh api user --jq .login)" = NyxAidios
     read -rp "PPA key fingerprint: " fingerprint
     read -rsp "Dedicated PPA key passphrase: " passphrase
     printf '\n'
     for environment in ppa-test ppa-stable; do
       gh variable set PPA_SIGNING_FINGERPRINT --repo NyxAidios/AWS-Connect \
         --env "$environment" --body "$fingerprint"
       gpg --armor --export-secret-keys "$fingerprint" |
         gh secret set PPA_SIGNING_KEY --repo NyxAidios/AWS-Connect --env "$environment"
       printf '%s' "$passphrase" |
         gh secret set PPA_SIGNING_PASSPHRASE --repo NyxAidios/AWS-Connect --env "$environment"
     done
   )
   ```

1. Once both PPAs and GitHub environments are ready, set the repository
   variables. Use the same Launchpad-verified email as above:

   ```bash
   read -rp "Public Launchpad upload email: " upload_email
   gh variable set PPA_UPLOAD_EMAIL --repo NyxAidios/AWS-Connect --body "$upload_email"
   gh variable set PPA_ENABLED --repo NyxAidios/AWS-Connect --body true
   unset upload_email
   ```

The environments limit which GitHub branch can read its credentials. A key
registered on a Launchpad account can sign uploads to any PPA that account
can upload to; the key itself is not restricted to one archive.

## 4. Verify the first build

1. Merge the integration into `dev`. In **Actions → Publish Ubuntu PPAs**,
   you can run a manual build to download the three unsigned source bundles
   without uploading anything. Manual runs never use the signing key.
1. After the version bump, merge a release-affecting PR from `dev` to `test`.
   Check **Publish Ubuntu PPAs** on GitHub and
   [AWS Connect Test](https://launchpad.net/~nyxaidios/+archive/ubuntu/aws-connect-test)
   under **View package details**. Check the exact source version and binary
   publication for each series. A successful upload job means the files were
   sent, not that Launchpad accepted or built them. The workflow can fail for
   one series while another already has a package in the PPA. Wait for
   successful publications for `noble`, `resolute`, and `stonking`, then test
   installation.
1. Merge `test` to `main` when the test packages are ready. Verify the three
   publications in [AWS Connect](https://launchpad.net/~nyxaidios/+archive/ubuntu/aws-connect).
   On Ubuntu, follow the [PPA installation steps](https://github.com/NyxAidios/AWS-Connect/wiki/Installation#ubuntu-ppa-repositories).

If an upload fails, check whether Launchpad recorded that exact source version
for the affected series. If it did not, use **Re-run failed jobs** or retry
only that series with `gh run rerun RUN_ID --job JOB_ID`. The successful
prepare job is reused, so these retries keep the original source version
and do not resubmit successful suites. If Launchpad already accepted the
source, check its build log rather than re-uploading it.

If you need new PPA source versions, rerun **all jobs** to regenerate bundles
for all three series with a new attempt suffix. Reruns still use the original
commit and workflow. To pick up a workflow fix, use a fresh manual source
preview from the corrected branch or a new release PR merge for automatic
uploads. Remove `PPA_ENABLED` to pause automatic uploads.

## How it builds

The workflow runs on a `test` or `main` push and verifies that the exact pushed
commit merged the expected same-repository release PR. This lets GitHub authorize
the protected branch, not a `refs/pull/*/merge` ref. Direct pushes and back-merges
do not upload. Each source bundle targets a single Ubuntu series in its generated
`debian/changelog`.
The app's upstream version is unchanged; the run number, attempt, and Ubuntu
release make each PPA package version distinct. Launchpad builds and runs the
headless tests using the Ubuntu SDK/Qt packages, with no AWS credentials.
The source step trusts only its own mounted checkout for Git commands, because
the container can run under a different user from the checkout owner.

Only the separate upload jobs read signing secrets. They share the prepared
artifact, each sign and send only their own series, and run one at a time
within a run without cancelling the other uploads on failure. They do not check out or
execute PR code. Forks, unmerged PRs, and manual runs do not upload. Launchpad
builds are independent of GitHub release assets and the weekly Windows/macOS
dependency builds.
