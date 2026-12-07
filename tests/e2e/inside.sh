#!/usr/bin/env bash
#
# Läuft im Container debian:bookworm (gestartet von tests/e2e/run.sh):
# installiert die Werkzeuge, führt den Assistenten von install.sh per expect
# aus und prüft das Ergebnis.
#
set -euo pipefail

PORT=${E2E_APP_PORT:-18090}
BASE="http://127.0.0.1:$PORT"
APP_DIR=/opt/wol-web
PW1='e2e-passwort-1'
PW2='e2e-neu-passwort-2'
TOKEN="eyJ$(head -c 160 /dev/zero | tr '\0' 'A')"
LOG_INSTALL=/tmp/install.log
LOG_SETPW=/tmp/set-password.log
LOG_KEEP=/tmp/keep.log
TMP=$(mktemp -d)
# Dummy-Token: cloudflared verbindet sich nie, also nicht lange darauf warten.
export TUNNEL_WAIT_SECONDS=5
# shellcheck disable=SC2016  # wörtliches "$argon2id$", keine Expansion gewollt
ARGON='$argon2id$'

step() { printf '\n=== %s\n' "$*"; }
pass() { printf 'OK    %s\n' "$*"; }
fail() { printf 'FEHLER %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- HTTP-Helfer

cookie_from() {
  sed -n 's/^[Ss]et-[Cc]ookie: session=\([^;]*\).*/\1/p' "$1" | tr -d '\r' | tail -n 1
}

# Login-Formular holen: setzt FORM_COOKIE und FORM_CSRF
fetch_login_form() {
  curl -sS -o "$TMP/login.html" -D "$TMP/login.h" "$BASE/login"
  FORM_COOKIE=$(cookie_from "$TMP/login.h")
  FORM_CSRF=$(sed -n 's/.*name="csrf_token" value="\([^"]*\)".*/\1/p' "$TMP/login.html" | head -n 1)
  [[ -n $FORM_COOKIE && -n $FORM_CSRF ]] || fail "Login-Formular ohne Session-Cookie oder CSRF-Token"
}

# login PASSWORT: setzt LOGIN_STATUS und SESSION (Passwort über stdin, nicht in ps)
login() {
  fetch_login_form
  LOGIN_STATUS=$(printf '%s' "$1" | curl -sS -o /dev/null -D "$TMP/post.h" -w '%{http_code}' \
    -H "Cookie: session=$FORM_COOKIE" \
    --data-urlencode "password@-" \
    --data-urlencode "csrf_token=$FORM_CSRF" \
    "$BASE/login")
  SESSION=$(cookie_from "$TMP/post.h")
}

# get_index SESSION: setzt INDEX_STATUS und INDEX_BODY
get_index() {
  INDEX_STATUS=$(curl -sS -o "$TMP/index.html" -w '%{http_code}' -H "Cookie: session=$1" "$BASE/")
  INDEX_BODY=$(cat "$TMP/index.html")
}

wake() {
  WAKE_STATUS=$(curl -sS -o "$TMP/wake.json" -w '%{http_code}' -X POST \
    -H "Cookie: session=$1" -H "X-CSRF-Token: $2" "$BASE/api/wake")
  WAKE_BODY=$(cat "$TMP/wake.json")
}

env_value() {
  sed -n "s/^$1='\(.*\)'\$/\1/p" "$APP_DIR/.env"
}

container_hash_sha() {
  docker compose exec -T app python -c \
    'import hashlib, os, sys; sys.stdout.write(hashlib.sha256(os.environ["PASSWORD_HASH"].encode()).hexdigest())' </dev/null
}

# ---------------------------------------------------------------- Vorbereitung

step "Werkzeuge installieren"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  ca-certificates curl gnupg git expect iproute2 openssl procps >/dev/null
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" \
  >/etc/apt/sources.list.d/docker.list
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  docker-ce-cli docker-buildx-plugin docker-compose-plugin >/dev/null
docker compose version

step "Arbeitskopie nach $APP_DIR kopieren"
mkdir -p "$APP_DIR"
tar -C /src --exclude=./.git --exclude=./.venv --exclude=./.agent --exclude=./.claude \
  --exclude=./.env --exclude=./.pytest_cache -cf - . | tar -C "$APP_DIR" -xf -
cd "$APP_DIR"

# ---------------------------------------------------------------- Installation

step "Assistent interaktiv über ein Pseudo-Terminal (expect)"
E2E_LOG=$LOG_INSTALL E2E_TOKEN=$TOKEN E2E_PASSWORD=$PW1 E2E_PORT=$PORT \
  expect "$APP_DIR/tests/e2e/wizard.exp" || fail "install.sh (Assistent) ist fehlgeschlagen"
pass "Installation abgeschlossen"

step "Prüfung 1: .env korrekt geschrieben"
[[ -f .env ]] || fail ".env fehlt"
[[ $(stat -c %a .env) == 600 ]] || fail ".env hat Rechte $(stat -c %a .env) statt 600"
[[ $(stat -c %U .env) == root ]] || fail ".env gehört nicht root"
for line in "TARGET_MAC='aa:bb:cc:dd:ee:ff'" "DEVICE_NAME='E2E-PC'" "APP_PORT='$PORT'" \
            "TARGET_IP=''" "STATUS_PORT='3389'" "SESSION_DAYS='30'" "TUNNEL_TOKEN='$TOKEN'" \
            "ALLOWED_EMAIL=''" "ACCESS_TEAM_DOMAIN=''" "ACCESS_AUD=''"; do
  grep -qxF -- "$line" .env || fail ".env: Zeile fehlt: ${line%%=*}=…"
done
grep -qE "^PASSWORD_HASH='\\\$argon2id\\\$[^']+'\$" .env || fail ".env: PASSWORD_HASH fehlt oder ist kein argon2id-Hash"
grep -qE "^SECRET_KEY='[0-9a-f]{64}'\$" .env || fail ".env: SECRET_KEY fehlt oder hat falsches Format"
grep -qE "^BROADCAST_ADDR='[0-9.]+'\$" .env || fail ".env: BROADCAST_ADDR fehlt"
if grep -qF -- "$PW1" .env; then fail ".env enthält das Klartext-Passwort"; fi
pass ".env vollständig, Rechte 600, Besitzer root"

step "Prüfung 2: Hash kommt unverändert im Container an"
grep -q "Hash-Abgleich: OK" "$LOG_INSTALL" || fail "Installer meldet keinen erfolgreichen Hash-Abgleich"
expected=$(printf '%s' "$(env_value PASSWORD_HASH)" | sha256sum | awk '{print $1}')
actual=$(container_hash_sha)
[[ $expected == "$actual" ]] || fail "SHA-256 des Hashs in .env und im Container weichen ab"
pass "SHA-256 identisch"

step "Prüfung 3: Login"
login "$PW1"
[[ $LOGIN_STATUS == 302 && -n $SESSION ]] || fail "Login mit richtigem Passwort: Status $LOGIN_STATUS"
OLD_SESSION=$SESSION
get_index "$SESSION"
[[ $INDEX_STATUS == 200 ]] || fail "Startseite nach Login: Status $INDEX_STATUS"
[[ $INDEX_BODY == *E2E-PC* ]] || fail "Startseite zeigt den Gerätenamen nicht"
pass "Login mit richtigem Passwort"
login "falsches-passwort-123"
[[ $LOGIN_STATUS == 401 ]] || fail "Login mit falschem Passwort: Status $LOGIN_STATUS statt 401"
pass "Falsches Passwort abgelehnt (401)"
anon=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE/")
[[ $anon == 302 ]] || fail "Startseite ohne Login: Status $anon statt 302"
pass "Startseite ohne Login leitet um"

step "Prüfung 6: Wecken"
csrf=$(sed -n 's/.*name="csrf-token" content="\([^"]*\)".*/\1/p' <<<"$INDEX_BODY" | head -n 1)
[[ -n $csrf ]] || fail "Startseite ohne CSRF-Meta-Tag"
wake "$OLD_SESSION" "$csrf"
[[ $WAKE_STATUS == 200 && $WAKE_BODY =~ \"ok\":\ ?true ]] || fail "Wecken: Status $WAKE_STATUS, Antwort $WAKE_BODY"
wake "$OLD_SESSION" "$csrf"
[[ $WAKE_STATUS == 429 ]] || fail "Zweites Wecken innerhalb 10 s: Status $WAKE_STATUS statt 429"
wake "$OLD_SESSION" "falsches-token"
[[ $WAKE_STATUS == 403 ]] || fail "Wecken mit falschem CSRF-Token: Status $WAKE_STATUS statt 403"
app_logs=$(docker compose logs --no-color app </dev/null)
[[ $app_logs == *"Wake-on-LAN gesendet"* ]] || fail "Wecken steht nicht im App-Log"
[[ $app_logs == *"Fehlgeschlagener Login"* ]] || fail "Fehlgeschlagener Login steht nicht im App-Log"
pass "Magic Packet gesendet, Drossel und CSRF greifen, Log vorhanden"

step "Prüfung 4: --set-password"
APP_PASSWORD=$PW2 bash ./install.sh --set-password --yes 2>&1 | tee "$LOG_SETPW"
get_index "$OLD_SESSION"
[[ $INDEX_STATUS == 302 ]] || fail "Alte Session nach Passwortwechsel noch gültig (Status $INDEX_STATUS)"
pass "Alte Session ungültig"
login "$PW1"
[[ $LOGIN_STATUS == 401 ]] || fail "Altes Passwort nach Wechsel: Status $LOGIN_STATUS statt 401"
pass "Altes Passwort abgelehnt"
login "$PW2"
[[ $LOGIN_STATUS == 302 ]] || fail "Neues Passwort: Status $LOGIN_STATUS statt 302"
get_index "$SESSION"
[[ $INDEX_STATUS == 200 ]] || fail "Startseite mit neuer Session: Status $INDEX_STATUS"
pass "Neues Passwort funktioniert"

step "Prüfung 7: erneuter Lauf mit --yes behält die Konfiguration"
before=$(sha256sum .env | awk '{print $1}')
bash ./install.sh --yes 2>&1 | tee "$LOG_KEEP"
[[ $(sha256sum .env | awk '{print $1}') == "$before" ]] || fail ".env wurde beim erneuten Lauf verändert"
grep -q "Hash-Abgleich: OK" "$LOG_KEEP" || fail "Erneuter Lauf ohne erfolgreichen Hash-Abgleich"
pass "Konfiguration beibehalten, Stack läuft"

step "Prüfung 5: keine Geheimnisse in Logs, Image, Umgebung oder ps"
for f in "$LOG_INSTALL" "$LOG_SETPW" "$LOG_KEEP"; do
  if grep -qF -e "$PW1" -e "$PW2" -e "$TOKEN" -e "$ARGON" "$f"; then
    fail "Geheimnis in $f"
  fi
done
app_logs=$(docker compose logs --no-color </dev/null 2>&1)
if grep -qF -e "$PW1" -e "$PW2" -e "$ARGON" <<<"$app_logs"; then fail "Geheimnis in den Container-Logs"; fi
app_env=$(docker compose exec -T app env </dev/null)
if grep -q '^TUNNEL_TOKEN=' <<<"$app_env"; then fail "Tunnel-Token steht in der Umgebung des App-Containers"; fi
envfiles=$(docker run --rm --pull never --entrypoint sh wol-web-app -c 'find / -xdev -type f -name .env 2>/dev/null' </dev/null || true)
[[ -z $envfiles ]] || fail ".env-Datei im Image: $envfiles"
# Nur nach Geheimnissen suchen: ".env" träfe auch "os.environ" im HEALTHCHECK.
history=$(docker history --no-trunc wol-web-app)
if grep -qF -e "$TOKEN" -e "$ARGON" -e "$PW1" -e "$PW2" <<<"$history"; then
  fail "Geheimnis in der Image-History"
fi
inspect=$(docker inspect --format '{{json .Config.Env}}' "$(docker compose ps -q app)" "$(docker compose ps -q cloudflared)")
if grep -qF -e "$PW1" -e "$PW2" <<<"$inspect"; then fail "Klartext-Passwort in der Container-Umgebung"; fi
procs=$(ps -eo args)
if grep -qF -e "$PW1" -e "$PW2" <<<"$procs"; then fail "Passwort in der Prozessliste"; fi
pass "Keine Geheimnisse gefunden"

step "Deinstallation"
bash ./install.sh --uninstall --yes
[[ -z $(docker compose ps -aq </dev/null) ]] || fail "Container nach --uninstall noch vorhanden"
[[ ! -f .env ]] || fail ".env nach --uninstall --yes noch vorhanden"
pass "Deinstallation entfernt Container, Image und .env"

rm -rf "$TMP"
printf '\nE2E: alle Prüfungen bestanden\n'
