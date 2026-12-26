#!/usr/bin/env bash
# Isolated check of the generated .htaccess against a local mirror of the deployed site.
# Usage: verify_htaccess_in_apache.sh <mirror-dir> [report|enforce]
# The mirror must contain index.html, assets/, static/, robots.txt and sitemap.xml copied from
# https://nijaaitrading.com. Runs httpd:2.4-alpine on 127.0.0.1:18080; touches nothing remote.
set -euo pipefail
MIRROR=$(cd "$1" && pwd); MODE=${2:-report}
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d); trap 'docker rm -f nija-htaccess-check >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT
cp -a "$MIRROR/." "$WORK/"
BUNDLE=$(ls "$WORK"/assets/index-*.js | head -1)
FLAG=(); [ "$MODE" = enforce ] && FLAG=(--enforce-csp)
python3 "$HERE/build_htaccess.py" --index "$WORK/index.html" --bundle "$BUNDLE" --out "$WORK/.htaccess" "${FLAG[@]}"
chmod -R a+rX "$WORK"
docker rm -f nija-htaccess-check >/dev/null 2>&1 || true
docker run -d --name nija-htaccess-check -p 127.0.0.1:18080:80 -v "$WORK":/usr/local/apache2/htdocs:ro \
  httpd:2.4-alpine sh -c "sed -i -e 's/^#LoadModule rewrite_module/LoadModule rewrite_module/' \
  -e 's/AllowOverride None/AllowOverride All/' /usr/local/apache2/conf/httpd.conf && httpd-foreground" >/dev/null
for _ in $(seq 30); do curl -s -o /dev/null http://127.0.0.1:18080/ && break; sleep 0.5; done
BASE=http://127.0.0.1:18080
fail=0
expect() { local want=$1 path=$2 got; got=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$path")
  printf '%-4s %-4s %s\n' "$want" "$got" "$path"; [ "$got" = "$want" ] || fail=1; }
echo "WANT GOT  PATH"
for p in $(grep -oE '<loc>[^<]+' "$WORK/sitemap.xml" | sed -E 's#<loc>https://nijaaitrading.com##'); do expect 200 "${p:-/}"; done
for p in /admin /dashboard /course-access /academy/dashboard /academy/ages-5-8/lesson/3 /academy/ages-66-plus/certificate \
         /legal/privacy /pricing/ /robots.txt /sitemap.xml /assets/$(basename "$BUNDLE") /static/nija-logo-official.png; do expect 200 "$p"; done
for p in /legal/foo /Pricing /legal/Privacy /ACADEMY/Ages-5-8 /this-does-not-exist-xyz /a/b/c /academy/ages-99-100 /academy/courses/x /pricingx /admin/../etc/passwd /.env /wp-login.php; do expect 404 "$p"; done
body404=$(curl -s "$BASE/this-does-not-exist-xyz" | sha256sum | cut -c1-16); bodyidx=$(sha256sum < "$WORK/index.html" | cut -c1-16)
echo "404 body == index.html: $([ "$body404" = "$bodyidx" ] && echo yes || { echo no; fail=1; })"
curl -sI "$BASE/" | grep -iE '^(strict-transport-security|content-security-policy)' | cut -c1-120
curl -sI "$BASE/" | grep -qi '^strict-transport-security: max-age=' || fail=1
echo "RESULT $([ $fail = 0 ] && echo PASS || echo FAIL)"
exit $fail
