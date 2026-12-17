#!/usr/bin/env bash
# Create a Play upload keystore and a gitignored keystore.properties next to
# the Android project. Run from anywhere. Does not overwrite an existing key.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

ks="watchtime-upload.jks"
props="keystore.properties"
alias="watchtime"

if [[ -e "$ks" || -e "$props" ]]; then
  echo "Refusing to overwrite $root/$ks or $root/$props." >&2
  echo "Move them aside first. The upload key must stay the same for every Play update." >&2
  exit 1
fi

if ! command -v keytool >/dev/null 2>&1; then
  echo "keytool is required (install a JDK)." >&2
  exit 1
fi
if ! command -v openssl >/dev/null 2>&1; then
  echo "openssl is required to generate a password." >&2
  exit 1
fi

# Read all of openssl's output before trimming. Cutting the pipe with head
# makes openssl die with SIGPIPE, and pipefail would abort the script.
pass="$(openssl rand -base64 32 | tr -d '/+=\n')"
pass="${pass:0:24}"
if [[ ${#pass} -lt 16 ]]; then
  echo "Could not generate a keystore password." >&2
  exit 1
fi

keytool -genkeypair -v \
  -storetype PKCS12 \
  -keystore "$ks" \
  -alias "$alias" \
  -keyalg RSA -keysize 2048 -validity 10000 \
  -storepass "$pass" -keypass "$pass" \
  -dname "CN=Watchtime Agent, OU=Android, O=Jwsoat Limited, C=NZ"

umask 077
cat > "$props" <<EOF
storeFile=$ks
storePassword=$pass
keyAlias=$alias
keyPassword=$pass
EOF
chmod 600 "$ks" "$props"

cat <<EOF

Wrote:
  $root/$ks
  $root/$props

Both files are gitignored. Keep copies offline. Play rejects an update signed
with a different upload key, and this password cannot be recovered from the repo.

Store password: $pass
Key alias:      $alias

GitHub Actions secrets for .github/workflows/android-bundle.yml
(run the base64 command yourself; this script does not print the keystore):
  WATCHTIME_STORE_PASSWORD    $pass
  WATCHTIME_KEY_ALIAS         $alias
  WATCHTIME_KEY_PASSWORD      $pass
  WATCHTIME_KEYSTORE_BASE64   base64 -w0 "$root/$ks"

Put the base64 output only in the repository's Actions secrets.

Release bundle, from android/:
  ./gradlew bundleRelease
The AAB is app/build/outputs/bundle/release/app-release.aab.
EOF
