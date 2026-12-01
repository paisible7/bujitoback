#!/usr/bin/env bash
set -euo pipefail
cd /home/paisible/web/apibudig.capslockdev.com/public_html
cp -a .env /home/paisible/.bujito_env_backup

if ! grep -q '^SASPAY_API_KEY=' .env; then
  {
    echo ''
    echo '# --- SasPay ---'
    OLD="$(grep '^PAYMENT_API_KEY=' .env | head -1 | cut -d= -f2- || true)"
    echo "SASPAY_API_KEY=${OLD}"
  } >> .env
fi

if ! grep -q '^SASPAY_WEBHOOK_SECRET=' .env; then
  echo 'SASPAY_WEBHOOK_SECRET=' >> .env
fi

if ! grep -q '^PAYMENT_WEBHOOK_SECRET=' .env; then
  echo 'PAYMENT_WEBHOOK_SECRET=' >> .env
fi

echo 'keys:'
grep -E '^[A-Za-z_][A-Za-z0-9_]*=' .env | cut -d= -f1
echo -n 'tracked: '
git ls-files .env || true
git check-ignore -v .env || true
