#!/usr/bin/env bash
# CFG_*-, OLD_*- und IN_*-Variablen werden indirekt über ${!name} gelesen:
# shellcheck disable=SC2034
#
# wol-web – Installer und Einrichtungsassistent
#
# Installiert die Wake-on-LAN-Web-App samt Cloudflare Tunnel als Docker-Compose-
# Stack. Aufruf (als root):
#
#   curl -fsSL https://raw.githubusercontent.com/jaameypr/wol-web/HEAD/install.sh | sudo bash
#   sudo ./install.sh [--update|--set-password|--reconfigure|--uninstall] [--yes]
#
# Alle Eingaben werden von /dev/tty gelesen, damit der Aufruf per Pipe funktioniert.
# Die Hauptlogik steckt in main(), das erst in der letzten Zeile aufgerufen wird:
# So liest Bash beim Aufruf per Pipe das ganze Skript, bevor etwas ausgeführt wird.

set -euo pipefail

# ---------------------------------------------------------------------------
# Einstellungen (per Umgebungsvariable überschreibbar)
# ---------------------------------------------------------------------------

REPO_URL="${REPO_URL:-https://github.com/jaameypr/wol-web.git}"
REPO_BRANCH="${REPO_BRANCH:-}"
DEFAULT_INSTALL_DIR="/opt/wol-web"
HEALTH_WAIT_SECONDS="${HEALTH_WAIT_SECONDS:-60}"
TUNNEL_WAIT_SECONDS="${TUNNEL_WAIT_SECONDS:-30}"
IMAGE_NAME="wol-web-app"

# Reihenfolge der Schlüssel in der .env
ENV_KEYS=(TUNNEL_TOKEN DEVICE_NAME TARGET_MAC TARGET_IP STATUS_PORT BROADCAST_ADDR
          APP_PORT SESSION_DAYS PASSWORD_HASH SECRET_KEY
          ACCESS_TEAM_DOMAIN ACCESS_AUD ALLOWED_EMAIL)

# Werte, die vom Aufrufer per Umgebung kommen dürfen (zusätzlich APP_PASSWORD)
INPUT_KEYS=(TUNNEL_TOKEN DEVICE_NAME TARGET_MAC TARGET_IP STATUS_PORT BROADCAST_ADDR
            APP_PORT SESSION_DAYS ACCESS_TEAM_DOMAIN ACCESS_AUD ALLOWED_EMAIL APP_PASSWORD)

MODE="install"
ASSUME_YES=0
NONINTERACTIVE=0
LOCAL_MODE=0
INSTALL_DIR_ENV="${INSTALL_DIR:-}"
INSTALL_DIR=""
CURRENT_APP_PORT=""
ENV_FILE=""
GENERATED_PASSWORD=""
NEW_PASSWORD=""
TMP_FILES=()

# ---------------------------------------------------------------------------
# Ausgabe
# ---------------------------------------------------------------------------

if [[ -t 1 ]]; then
  C_RED=$'\033[31m'; C_GREEN=$'\033[32m'; C_YELLOW=$'\033[33m'
  C_BLUE=$'\033[34m'; C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'; C_RESET=$'\033[0m'
else
  C_RED=""; C_GREEN=""; C_YELLOW=""; C_BLUE=""; C_BOLD=""; C_DIM=""; C_RESET=""
fi

info()  { printf '%s==>%s %s\n' "$C_BLUE" "$C_RESET" "$*"; }
ok()    { printf '%s✔%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn()  { printf '%s!%s %s\n' "$C_YELLOW" "$C_RESET" "$*" >&2; }
die()   { printf '%s✘ Fehler:%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; exit 1; }
title() { printf '\n%s%s%s\n' "$C_BOLD" "$*" "$C_RESET"; }

usage() {
  cat <<'EOF'
wol-web – Installer für die Wake-on-LAN-Web-App

Aufruf:  sudo ./install.sh [MODUS] [--yes]

Modi:
  (ohne)            Installation bzw. erneuter Lauf mit Einrichtungsassistent
  --update          Code aktualisieren, Image neu bauen, Container neu starten
  --set-password    Neues Passwort setzen (alle bestehenden Anmeldungen enden)
  --reconfigure     Einstellungen ändern (vorhandene Werte als Vorgabe)
  --uninstall       Container und Image entfernen, optional Verzeichnis löschen
  --yes, -y         Rückfragen automatisch mit "ja" beantworten
  --help, -h        Diese Hilfe

Umgebungsvariablen:
  REPO_URL, REPO_BRANCH, INSTALL_DIR (Standard /opt/wol-web)
  Für eine Installation ohne Rückfragen: TUNNEL_TOKEN, TARGET_MAC und APP_PASSWORD,
  optional DEVICE_NAME, TARGET_IP, STATUS_PORT, BROADCAST_ADDR, APP_PORT,
  SESSION_DAYS, ACCESS_TEAM_DOMAIN, ACCESS_AUD, ALLOWED_EMAIL.
  APP_PASSWORD wird sofort gehasht und verworfen.
EOF
}

# ---------------------------------------------------------------------------
# Aufräumen
# ---------------------------------------------------------------------------

cleanup() {
  local f
  for f in "${TMP_FILES[@]}"; do
    rm -f -- "$f"
  done
  # Falls ein verdeckter Prompt per Strg+C abgebrochen wurde: Echo wieder an.
  if [[ -t 0 ]] || tty_available; then
    stty echo </dev/tty 2>/dev/null || true
  fi
  unset NEW_PASSWORD APP_PASSWORD IN_APP_PASSWORD GENERATED_PASSWORD
}

# ---------------------------------------------------------------------------
# Eingaben von /dev/tty
# ---------------------------------------------------------------------------

tty_available() {
  ( exec 3</dev/tty ) 2>/dev/null
}

require_tty() {
  tty_available || die "Keine Konsole verfügbar. Für eine Installation ohne Rückfragen alle Werte per Umgebungsvariablen setzen (siehe README)."
}

# ask VAR "Frage" "Vorgabe"  – liest eine Zeile; leer = Vorgabe
ask() {
  local __var=$1 __question=$2 __default=${3:-} __answer=""
  require_tty
  if [[ -n $__default ]]; then
    printf '%s?%s %s %s[%s]%s: ' "$C_BLUE" "$C_RESET" "$__question" "$C_DIM" "$__default" "$C_RESET" >/dev/tty
  else
    printf '%s?%s %s: ' "$C_BLUE" "$C_RESET" "$__question" >/dev/tty
  fi
  IFS= read -r __answer </dev/tty || __answer=""
  [[ -z $__answer ]] && __answer=$__default
  printf -v "$__var" '%s' "$__answer"
}

# ask_secret VAR "Frage" – verdeckte Eingabe
ask_secret() {
  local __var=$1 __question=$2 __answer=""
  require_tty
  printf '%s?%s %s: ' "$C_BLUE" "$C_RESET" "$__question" >/dev/tty
  IFS= read -r -s __answer </dev/tty || __answer=""
  printf '\n' >/dev/tty
  printf -v "$__var" '%s' "$__answer"
}

# confirm "Frage" [j|n]  – Vorgabe n
confirm() {
  local question=$1 default=${2:-n} hint answer
  if (( ASSUME_YES )); then
    return 0
  fi
  if ! tty_available; then
    [[ $default == j ]]
    return
  fi
  if [[ $default == j ]]; then hint="[J/n]"; else hint="[j/N]"; fi
  printf '%s?%s %s %s: ' "$C_BLUE" "$C_RESET" "$question" "$hint" >/dev/tty
  IFS= read -r answer </dev/tty || answer=""
  answer=${answer:-$default}
  [[ $answer =~ ^[JjYy] ]]
}

# ---------------------------------------------------------------------------
# Prüfungen und Normalisierung
# ---------------------------------------------------------------------------

normalize_mac() {
  local mac=${1//[[:space:]]/}
  mac=${mac//-/:}
  mac=$(printf '%s' "$mac" | tr '[:upper:]' '[:lower:]')
  if [[ $mac =~ ^[0-9a-f]{12}$ ]]; then
    mac="${mac:0:2}:${mac:2:2}:${mac:4:2}:${mac:6:2}:${mac:8:2}:${mac:10:2}"
  fi
  [[ $mac =~ ^([0-9a-f]{2}:){5}[0-9a-f]{2}$ ]] || return 1
  printf '%s' "$mac"
}

valid_ipv4() {
  local ip=$1 octet
  [[ $ip =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
  for octet in "${BASH_REMATCH[@]:1}"; do
    [[ $octet =~ ^(0|[1-9][0-9]{0,2})$ ]] && (( octet <= 255 )) || return 1
  done
}

valid_port() {
  [[ $1 =~ ^[0-9]{1,5}$ ]] && (( 10#$1 >= 1 && 10#$1 <= 65535 ))
}

valid_days() {
  [[ $1 =~ ^[0-9]{1,4}$ ]] && (( 10#$1 >= 1 && 10#$1 <= 3650 ))
}

# Tunnel-Token: Base64-JSON, beginnt immer mit "eyJ"
valid_token() {
  [[ $1 =~ ^eyJ[A-Za-z0-9_=+/-]{100,}$ ]]
}

valid_email() {
  [[ $1 =~ ^[^[:space:]@\']+@[^[:space:]@\']+\.[^[:space:]@\']+$ ]]
}

# Werte landen in .env als KEY='wert': kein ' und keine Steuerzeichen erlaubt.
safe_value() {
  [[ $1 != *"'"* && ! $1 =~ [[:cntrl:]] ]]
}

# Akzeptiert auch den ganzen Befehl "cloudflared service install eyJ..."
extract_token() {
  local t=$1
  t=${t//[[:space:]]/ }
  t=${t%"${t##*[! ]}"}
  printf '%s' "${t##* }"
}

normalize_team_domain() {
  local d=$1
  d=${d#https://}
  d=${d#http://}
  d=${d%%/*}
  printf '%s' "$d" | tr '[:upper:]' '[:lower:]'
}

# ---------------------------------------------------------------------------
# System
# ---------------------------------------------------------------------------

require_root() {
  [[ $(id -u) -eq 0 ]] || die "Bitte als root ausführen (z. B. mit sudo)."
}

check_os() {
  local ids=""
  if [[ -r /etc/os-release ]]; then
    # shellcheck source=/dev/null
    ids=$(. /etc/os-release && printf '%s %s' "${ID:-}" "${ID_LIKE:-}")
  fi
  if [[ " $ids " =~ [[:space:]](debian|ubuntu)[[:space:]] ]]; then
    return
  fi
  warn "Getestet ist der Installer nur unter Debian und Ubuntu (erkannt: ${ids:-unbekannt})."
  confirm "Trotzdem fortfahren?" n || die "Abgebrochen."
}

apt_install() {
  command -v apt-get >/dev/null 2>&1 || return 1
  DEBIAN_FRONTEND=noninteractive apt-get update -qq </dev/null >/dev/null &&
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" </dev/null >/dev/null
}

check_deps() {
  if ! command -v docker >/dev/null 2>&1; then
    warn "Docker ist nicht installiert."
    command -v curl >/dev/null 2>&1 || die "Für die Docker-Installation wird curl benötigt (apt-get install curl)."
    if confirm "Docker jetzt über das offizielle Skript von get.docker.com installieren?" j; then
      info "Installiere Docker …"
      curl -fsSL https://get.docker.com | sh
    else
      die "Docker wird benötigt: https://docs.docker.com/engine/install/"
    fi
  fi
  docker info >/dev/null 2>&1 || die "Der Docker-Dienst läuft nicht (systemctl start docker)."
  docker compose version >/dev/null 2>&1 \
    || die "Docker Compose (Plugin) fehlt: apt-get install docker-compose-plugin"

  if ! command -v git >/dev/null 2>&1 && ! command -v curl >/dev/null 2>&1; then
    if confirm "Weder git noch curl gefunden. git jetzt installieren?" j && apt_install git; then
      ok "git installiert"
    else
      die "Bitte git oder curl installieren."
    fi
  fi
  if ! command -v openssl >/dev/null 2>&1; then
    if confirm "openssl fehlt. Jetzt installieren?" j && apt_install openssl; then
      ok "openssl installiert"
    else
      die "Bitte openssl installieren."
    fi
  fi
  command -v sha256sum >/dev/null 2>&1 || die "sha256sum fehlt (Paket coreutils)."
}

# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------

locate_repo() {
  local src=${BASH_SOURCE[0]:-} dir=""
  if [[ -n $src && -f $src ]]; then
    dir=$(cd "$(dirname "$src")" && pwd -P)
  fi
  if [[ -z $INSTALL_DIR_ENV && -n $dir && -f $dir/docker-compose.yml && -d $dir/app ]]; then
    LOCAL_MODE=1
    INSTALL_DIR=$dir
  else
    INSTALL_DIR=${INSTALL_DIR_ENV:-$DEFAULT_INSTALL_DIR}
  fi
  ENV_FILE="$INSTALL_DIR/.env"
}

github_tarball_url() {
  local url=${REPO_URL%.git} ref=${REPO_BRANCH:-HEAD}
  [[ $url =~ ^https://github\.com/[^/]+/[^/]+$ ]] || return 1
  printf '%s/archive/%s.tar.gz' "$url" "$ref"
}

# Klonen bzw. aktualisieren. $1 = 1: vorhandene Installation aktualisieren
sync_repo() {
  local update=${1:-0} url
  if [[ -d $INSTALL_DIR/.git ]]; then
    if (( update )) || (( ! LOCAL_MODE )); then
      command -v git >/dev/null 2>&1 || die "git fehlt, um $INSTALL_DIR zu aktualisieren."
      info "Aktualisiere $INSTALL_DIR …"
      if [[ -n $REPO_BRANCH ]]; then
        git -C "$INSTALL_DIR" fetch --quiet origin "$REPO_BRANCH" </dev/null
        git -C "$INSTALL_DIR" checkout --quiet "$REPO_BRANCH" </dev/null
      fi
      git -C "$INSTALL_DIR" pull --ff-only --quiet </dev/null \
        || die "Aktualisierung fehlgeschlagen (lokale Änderungen in $INSTALL_DIR?)."
    fi
    return
  fi
  if (( LOCAL_MODE )); then
    if (( update )); then
      warn "$INSTALL_DIR ist kein Git-Repository – Code wird nicht aktualisiert."
    fi
    return 0
  fi
  if [[ -f $INSTALL_DIR/docker-compose.yml && ! -d $INSTALL_DIR/.git ]] && ! command -v curl >/dev/null 2>&1; then
    warn "$INSTALL_DIR ist kein Git-Repository – Code wird nicht aktualisiert."
    return
  fi
  if command -v git >/dev/null 2>&1 && [[ ! -e $INSTALL_DIR/docker-compose.yml ]]; then
    info "Klone $REPO_URL nach $INSTALL_DIR …"
    if [[ -n $REPO_BRANCH ]]; then
      git clone --quiet --branch "$REPO_BRANCH" "$REPO_URL" "$INSTALL_DIR" </dev/null
    else
      git clone --quiet "$REPO_URL" "$INSTALL_DIR" </dev/null
    fi
    return
  fi
  url=$(github_tarball_url) || die "Ohne git kann nur von GitHub geladen werden (REPO_URL=$REPO_URL)."
  info "Lade $url …"
  mkdir -p "$INSTALL_DIR"
  curl -fsSL "$url" | tar -xz --strip-components=1 -C "$INSTALL_DIR"
}

compose() {
  docker compose --project-directory "$INSTALL_DIR" -f "$INSTALL_DIR/docker-compose.yml" "$@"
}

build_image() {
  info "Baue das Docker-Image $IMAGE_NAME (das dauert beim ersten Mal etwas) …"
  compose build "$@" app </dev/null
  ok "Image gebaut"
}

# ---------------------------------------------------------------------------
# .env lesen und schreiben
# ---------------------------------------------------------------------------

is_env_key() {
  local k
  for k in "${ENV_KEYS[@]}"; do
    [[ $k == "$1" ]] && return 0
  done
  return 1
}

# Liest .env in OLD_<KEY> – ohne "source", damit nichts ausgeführt wird.
read_env_file() {
  local line key val k
  for k in "${ENV_KEYS[@]}"; do
    printf -v "OLD_$k" '%s' ""
  done
  [[ -f $ENV_FILE ]] || return 0
  while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}
    [[ $line =~ ^[[:space:]]*(#|$) ]] && continue
    [[ $line =~ ^[[:space:]]*(export[[:space:]]+)?([A-Z_][A-Z0-9_]*)=(.*)$ ]] || continue
    key=${BASH_REMATCH[2]}
    val=${BASH_REMATCH[3]}
    is_env_key "$key" || continue
    if [[ $val =~ ^\'(.*)\'[[:space:]]*$ ]]; then
      val=${BASH_REMATCH[1]}
    elif [[ $val =~ ^\"(.*)\"[[:space:]]*$ ]]; then
      val=${BASH_REMATCH[1]}
    fi
    printf -v "OLD_$key" '%s' "$val"
  done <"$ENV_FILE"
}

old() {
  local n="OLD_$1"
  printf '%s' "${!n:-}"
}

input() {
  local n="IN_$1"
  printf '%s' "${!n:-}"
}

cfg() {
  local n="CFG_$1"
  printf '%s' "${!n:-}"
}

write_env() {
  local tmp k v
  tmp=$(mktemp "$INSTALL_DIR/.env.XXXXXX")
  TMP_FILES+=("$tmp")
  chmod 600 "$tmp"
  {
    printf '# wol-web – erzeugt von install.sh am %s\n' "$(date -u '+%Y-%m-%d %H:%M UTC')"
    printf "# Werte in einfachen Anführungszeichen, damit Docker Compose nichts interpoliert.\n"
    for k in "${ENV_KEYS[@]}"; do
      v=$(cfg "$k")
      safe_value "$v" || die "Ungültiges Zeichen im Wert für $k."
      printf "%s='%s'\n" "$k" "$v"
    done
  } >"$tmp"
  chown root:root "$tmp" 2>/dev/null || true
  mv -f -- "$tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  ok ".env geschrieben ($ENV_FILE, nur für root lesbar)"
}

# CFG_* aus der vorhandenen .env übernehmen
cfg_from_old() {
  local k
  for k in "${ENV_KEYS[@]}"; do
    printf -v "CFG_$k" '%s' "$(old "$k")"
  done
}

# ---------------------------------------------------------------------------
# Netzwerk
# ---------------------------------------------------------------------------

detect_broadcast() {
  local dev brd=""
  if command -v ip >/dev/null 2>&1; then
    dev=$(ip -o route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')
    if [[ -n $dev ]]; then
      brd=$(ip -o -f inet addr show dev "$dev" 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "brd") { print $(i + 1); exit }}')
    fi
  fi
  printf '%s' "${brd:-255.255.255.255}"
}

app_running() {
  [[ -f $INSTALL_DIR/docker-compose.yml ]] || return 1
  [[ -n $(compose ps -q --status running app 2>/dev/null </dev/null) ]]
}

# 0 = Port belegt (die eigene laufende App zählt nicht)
port_in_use() {
  local port=$1 out
  command -v ss >/dev/null 2>&1 || return 1
  out=$(ss -Hltn "sport = :$port" 2>/dev/null || true)
  [[ -n $out ]] || return 1
  if [[ -n $CURRENT_APP_PORT && $port == "$CURRENT_APP_PORT" ]] && app_running; then
    return 1
  fi
  return 0
}

# ---------------------------------------------------------------------------
# Passwort
# ---------------------------------------------------------------------------

ask_new_password() {
  local pw
  if [[ -n $(input APP_PASSWORD) ]]; then
    pw=$(input APP_PASSWORD)
    (( ${#pw} >= 10 )) || die "APP_PASSWORD muss mindestens 10 Zeichen lang sein."
    NEW_PASSWORD=$pw
    unset pw IN_APP_PASSWORD
    return
  fi
  while :; do
    ask_secret pw "Passwort für die Weboberfläche (mind. 10 Zeichen, leer = zufällig erzeugen)"
    if [[ -z $pw ]]; then
      GENERATED_PASSWORD=$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | cut -c1-20)
      [[ ${#GENERATED_PASSWORD} -ge 16 ]] || die "Zufallspasswort konnte nicht erzeugt werden."
      NEW_PASSWORD=$GENERATED_PASSWORD
      ok "Zufälliges Passwort erzeugt – es wird am Ende einmalig angezeigt."
      break
    fi
    if (( ${#pw} < 10 )); then
      warn "Das Passwort ist zu kurz (mindestens 10 Zeichen)."
      continue
    fi
    NEW_PASSWORD=$pw
    break
  done
  unset pw
}

# Hash im Container erzeugen; das Passwort wird danach sofort verworfen.
make_hash() {
  local hash
  hash=$(printf '%s' "$NEW_PASSWORD" | docker run --rm -i --pull never --network none "$IMAGE_NAME" python -m app.hashpw) \
    || die "Passwort-Hash konnte nicht erzeugt werden."
  unset NEW_PASSWORD
  [[ $hash == \$argon2id\$* ]] || die "Unerwartete Ausgabe beim Erzeugen des Passwort-Hashs."
  CFG_PASSWORD_HASH=$hash
  unset hash
}

# ---------------------------------------------------------------------------
# Assistent
# ---------------------------------------------------------------------------

# Vorgabe für ein Feld: Umgebung > vorhandene .env > Standard
default_for() {
  local v
  v=$(input "$1")
  [[ -n $v ]] || v=$(old "$1")
  [[ -n $v ]] || v=${2:-}
  printf '%s' "$v"
}

# Setzt CFG_<KEY>: nicht-interaktiv aus der Vorgabe, sonst per Frage mit Prüfung.
# field KEY "Frage" "Standard" validator [Fehlermeldung]
field() {
  local key=$1 question=$2 std=${3:-} validator=$4 msg=${5:-"Ungültige Eingabe."} def answer
  def=$(default_for "$key" "$std")
  while :; do
    if (( NONINTERACTIVE )); then
      answer=$def
    else
      ask answer "$question" "$def"
      [[ $answer == "-" ]] && answer=""
    fi
    if "$validator" "$answer" && safe_value "$answer"; then
      printf -v "CFG_$key" '%s' "$answer"
      return
    fi
    (( NONINTERACTIVE )) && die "$key: $msg"
    warn "$msg"
  done
}

v_any()      { true; }
v_name()     { [[ -n $1 && ${#1} -le 64 ]]; }
v_ip_opt()   { [[ -z $1 ]] || valid_ipv4 "$1"; }
v_email_opt(){ [[ -z $1 ]] || valid_email "$1"; }

ask_token() {
  local def token
  def=$(default_for TUNNEL_TOKEN "")
  if (( NONINTERACTIVE )); then
    token=$(extract_token "$def")
    valid_token "$token" || die "TUNNEL_TOKEN hat nicht das erwartete Format (beginnt mit eyJ…)."
    CFG_TUNNEL_TOKEN=$token
    return
  fi
  title "Cloudflare Tunnel"
  cat <<'EOF'
  So bekommst du den Token:
    1. https://one.dash.cloudflare.com → Networks → Tunnels → "Create a tunnel"
    2. Typ "Cloudflared", Name vergeben (z. B. wol-web), speichern
    3. Beim Installationsbefehl den langen Token kopieren (beginnt mit "eyJ").
       Der ganze Befehl darf auch eingefügt werden – der Token wird herausgelöst.
EOF
  while :; do
    if [[ -n $def ]]; then
      ask_secret token "Tunnel-Token eingeben (Enter = vorhandenen behalten)"
      [[ -z $token ]] && token=$def
    else
      ask_secret token "Tunnel-Token eingeben"
    fi
    token=$(extract_token "$token")
    if valid_token "$token"; then
      CFG_TUNNEL_TOKEN=$token
      ok "Token-Format in Ordnung"
      return
    fi
    warn "Das sieht nicht wie ein Tunnel-Token aus (langer Text, beginnt mit \"eyJ\")."
  done
}

ask_mac() {
  local def answer mac
  def=$(default_for TARGET_MAC "")
  while :; do
    if (( NONINTERACTIVE )); then
      answer=$def
    else
      ask answer "MAC-Adresse des PCs (z. B. AA:BB:CC:DD:EE:FF oder AA-BB-…)" "$def"
    fi
    if mac=$(normalize_mac "$answer"); then
      CFG_TARGET_MAC=$mac
      return
    fi
    (( NONINTERACTIVE )) && die "TARGET_MAC ist keine gültige MAC-Adresse."
    warn "Ungültige MAC-Adresse. Erwartet werden 6 Hex-Paare, getrennt durch : oder -."
  done
}

ask_app_port() {
  local def answer
  def=$(default_for APP_PORT 8090)
  while :; do
    if (( NONINTERACTIVE )); then
      answer=$def
    else
      ask answer "Lokaler Port der App (nur 127.0.0.1)" "$def"
    fi
    if ! valid_port "$answer"; then
      (( NONINTERACTIVE )) && die "APP_PORT ist kein gültiger Port."
      warn "Bitte eine Zahl von 1 bis 65535 eingeben."
      continue
    fi
    if port_in_use "$answer"; then
      (( NONINTERACTIVE )) && die "Port $answer ist bereits belegt."
      warn "Port $answer ist bereits belegt. Bitte einen anderen wählen."
      continue
    fi
    CFG_APP_PORT=$answer
    return
  done
}

ask_access() {
  local def_email
  def_email=$(default_for ALLOWED_EMAIL "")
  if (( ! NONINTERACTIVE )); then
    title "Optional: Anmeldung über Cloudflare Access"
    cat <<'EOF'
  Wenn vor der App eine Cloudflare-Access-Application liegt, kann die App den
  signierten Access-Token prüfen und dich ohne Passwort anmelden.
  Benötigt: erlaubte E-Mail, Team-Domain (z. B. meinteam.cloudflareaccess.com)
  und den "Application Audience (AUD) Tag" der Access-Application.
EOF
    local default_answer=n
    [[ -n $def_email ]] && default_answer=j
    if ! confirm "Cloudflare-Access-Login einrichten?" "$default_answer"; then
      CFG_ALLOWED_EMAIL=""; CFG_ACCESS_TEAM_DOMAIN=""; CFG_ACCESS_AUD=""
      return
    fi
  elif [[ -z $def_email && -z $(default_for ACCESS_TEAM_DOMAIN "") && -z $(default_for ACCESS_AUD "") ]]; then
    CFG_ALLOWED_EMAIL=""; CFG_ACCESS_TEAM_DOMAIN=""; CFG_ACCESS_AUD=""
    return
  fi
  field ALLOWED_EMAIL "Erlaubte E-Mail-Adresse" "" valid_email "Bitte eine gültige E-Mail-Adresse eingeben."
  field ACCESS_TEAM_DOMAIN "Team-Domain (z. B. meinteam.cloudflareaccess.com)" "" v_team \
    "Bitte die Team-Domain angeben, z. B. meinteam.cloudflareaccess.com."
  CFG_ACCESS_TEAM_DOMAIN=$(normalize_team_domain "$CFG_ACCESS_TEAM_DOMAIN")
  field ACCESS_AUD "Application Audience (AUD) Tag" "" v_aud "Der AUD-Tag besteht aus Buchstaben und Ziffern (meist 64 Zeichen)."
}

v_team() {
  local d
  d=$(normalize_team_domain "$1")
  [[ $d =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$ ]]
}

v_aud() { [[ $1 =~ ^[A-Za-z0-9]{16,128}$ ]]; }

# Alle Fragen in der festgelegten Reihenfolge. $1 = 1: vorhandenes Passwort darf bleiben
run_wizard() {
  local keep_hash_possible=${1:-0} brd
  if (( ! NONINTERACTIVE )); then
    title "Einrichtung von wol-web"
    printf '  Vorgaben stehen in [Klammern] – Enter übernimmt sie, "-" leert einen optionalen Wert.\n'
  fi

  ask_token

  (( NONINTERACTIVE )) || title "Ziel-PC"
  field DEVICE_NAME "Gerätename" "Haupt-PC" v_name "Bitte einen Namen mit höchstens 64 Zeichen eingeben."
  ask_mac
  (( NONINTERACTIVE )) || printf '  Tipp: Gib dem PC im Router eine feste IP (DHCP-Reservierung), damit der Status stimmt.\n'
  field TARGET_IP "IP-Adresse des PCs für die Statusanzeige (optional, leer = ohne Status)" "" v_ip_opt \
    "Bitte eine IPv4-Adresse wie 192.168.1.20 eingeben oder leer lassen."
  if [[ -n $CFG_TARGET_IP ]]; then
    field STATUS_PORT "TCP-Port für die Statusprüfung (3389 = Remotedesktop)" 3389 valid_port \
      "Bitte eine Zahl von 1 bis 65535 eingeben."
  else
    CFG_STATUS_PORT=$(default_for STATUS_PORT 3389)
    valid_port "$CFG_STATUS_PORT" || CFG_STATUS_PORT=3389
  fi
  brd=$(detect_broadcast)
  field BROADCAST_ADDR "Broadcast-Adresse des Heimnetzes" "$brd" valid_ipv4 \
    "Bitte eine IPv4-Adresse wie 192.168.1.255 eingeben."

  (( NONINTERACTIVE )) || title "Web-App"
  ask_app_port

  if (( keep_hash_possible )) && [[ -n $(old PASSWORD_HASH) ]] && [[ -z $(input APP_PASSWORD) ]] \
      && { (( NONINTERACTIVE )) || ! confirm "Passwort ändern?" n; }; then
    CFG_PASSWORD_HASH=$(old PASSWORD_HASH)
  else
    ask_new_password
    info "Erzeuge Passwort-Hash (argon2id) …"
    make_hash
    ok "Passwort-Hash erzeugt"
  fi

  field SESSION_DAYS "Wie viele Tage bleibt man angemeldet?" 30 valid_days \
    "Bitte eine Zahl von 1 bis 3650 eingeben."

  ask_access

  CFG_SECRET_KEY=$(old SECRET_KEY)
  if [[ ! $CFG_SECRET_KEY =~ ^[0-9a-f]{64}$ ]]; then
    CFG_SECRET_KEY=$(openssl rand -hex 32)
  fi
}

# Ist .env schon da: Behalten / Ändern / Neu. Gibt "keep", "change" oder "new" aus.
choose_env_mode() {
  local answer
  if [[ ! -f $ENV_FILE ]]; then
    printf 'new'
    return
  fi
  if [[ $MODE == reconfigure ]] || (( NONINTERACTIVE )); then
    printf 'change'
    return
  fi
  if (( ASSUME_YES )) || ! tty_available; then
    printf 'keep'
    return
  fi
  while :; do
    printf '%s?%s Es gibt bereits eine Konfiguration (%s). [B]ehalten / [Ä]ndern / [N]eu %s[B]%s: ' \
      "$C_BLUE" "$C_RESET" "$ENV_FILE" "$C_DIM" "$C_RESET" >/dev/tty
    IFS= read -r answer </dev/tty || answer=""
    case ${answer:-B} in
      [Bb]*) printf 'keep'; return ;;
      [ÄäAa]*) printf 'change'; return ;;
      [Nn]*) printf 'new'; return ;;
      *) printf 'Bitte B, Ä oder N eingeben.\n' >/dev/tty ;;
    esac
  done
}

configure() {
  local env_mode
  read_env_file
  CURRENT_APP_PORT=$(old APP_PORT)
  env_mode=$(choose_env_mode)
  case $env_mode in
    keep)
      ok "Vorhandene Konfiguration wird beibehalten."
      return
      ;;
    new)
      local k
      for k in "${ENV_KEYS[@]}"; do printf -v "OLD_$k" '%s' ""; done
      ;;
  esac
  if (( ! NONINTERACTIVE )); then
    require_tty
  fi
  run_wizard "$([[ $env_mode == change ]] && echo 1 || echo 0)"
  write_env
}

# ---------------------------------------------------------------------------
# Start und Prüfung
# ---------------------------------------------------------------------------

start_stack() {
  info "Starte die Container …"
  compose up -d --remove-orphans "$@" </dev/null
}

wait_healthy() {
  local deadline=$((SECONDS + HEALTH_WAIT_SECONDS))
  info "Warte bis zu ${HEALTH_WAIT_SECONDS} s auf /healthz …"
  until compose exec -T app python -c \
      "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ['APP_PORT'], timeout=2)" \
      </dev/null >/dev/null 2>&1; do
    if (( SECONDS >= deadline )); then
      compose logs --no-color --tail 40 app </dev/null >&2 || true
      die "Die App ist nach ${HEALTH_WAIT_SECONDS} s nicht erreichbar (Logs siehe oben)."
    fi
    sleep 2
  done
  ok "App läuft (/healthz antwortet)"
}

# Vergleicht den SHA-256 des Hashs aus .env mit dem im Container. Der Hash selbst
# wird nie ausgegeben.
verify_hash() {
  local expected actual
  read_env_file
  expected=$(printf '%s' "$(old PASSWORD_HASH)" | sha256sum | awk '{print $1}')
  actual=$(compose exec -T app python -c \
    'import hashlib, os, sys; sys.stdout.write(hashlib.sha256(os.environ.get("PASSWORD_HASH", "").encode()).hexdigest())' \
    </dev/null 2>/dev/null) || actual=""
  if [[ -n $actual && $expected == "$actual" ]]; then
    ok "Hash-Abgleich: OK (der Passwort-Hash kommt unverändert im Container an)"
  else
    die "Hash-Abgleich fehlgeschlagen: Der Passwort-Hash im Container weicht von .env ab."
  fi
}

check_tunnel() {
  local deadline=$((SECONDS + TUNNEL_WAIT_SECONDS)) logs
  info "Warte bis zu ${TUNNEL_WAIT_SECONDS} s auf die Tunnel-Verbindung …"
  while :; do
    logs=$(compose logs --no-color cloudflared </dev/null 2>&1 || true)
    if [[ $logs == *"Registered tunnel connection"* ]]; then
      ok "Cloudflare Tunnel verbunden"
      return 0
    fi
    if (( SECONDS >= deadline )); then
      warn "Keine Tunnel-Verbindung erkannt. Token prüfen: docker compose logs cloudflared"
      return 0
    fi
    sleep 2
  done
}

print_commands() {
  local d=$INSTALL_DIR
  cat <<EOF

${C_BOLD}Nützliche Befehle${C_RESET}
  Logs ansehen:       cd $d && docker compose logs -f
  Neustart:           cd $d && docker compose restart
  Update:             sudo $d/install.sh --update
  Passwort ändern:    sudo $d/install.sh --set-password
  Neu konfigurieren:  sudo $d/install.sh --reconfigure
  Deinstallation:     sudo $d/install.sh --uninstall
EOF
}

print_generated_password() {
  [[ -n $GENERATED_PASSWORD ]] || return 0
  cat <<EOF

${C_YELLOW}${C_BOLD}Dein zufällig erzeugtes Passwort (wird nur jetzt angezeigt):${C_RESET}

    ${C_BOLD}${GENERATED_PASSWORD}${C_RESET}

Bitte sicher aufbewahren, z. B. im Passwort-Manager.
EOF
  GENERATED_PASSWORD=""
}

print_summary() {
  local port
  read_env_file
  port=$(old APP_PORT)
  title "Fertig – wol-web läuft."
  cat <<EOF

${C_BOLD}Jetzt in Cloudflare Zero Trust (https://one.dash.cloudflare.com):${C_RESET}
  1. Networks → Tunnels → dein Tunnel → "Public Hostname" hinzufügen:
       Hostname: wake.deinedomain.de
       Service:  HTTP → localhost:${port:-8090}
  2. ${C_YELLOW}Dringend empfohlen:${C_RESET} eine Access-Policy davorschalten
       (Access → Applications → Self-hosted, Hostname wake.deinedomain.de,
        Policy "Allow" nur für deine eigene E-Mail-Adresse).
EOF
  print_generated_password
  print_commands
}

# ---------------------------------------------------------------------------
# Modi
# ---------------------------------------------------------------------------

require_installed() {
  [[ -f $INSTALL_DIR/docker-compose.yml ]] || die "Keine Installation in $INSTALL_DIR gefunden."
  [[ -f $ENV_FILE ]] || die "Keine Konfiguration ($ENV_FILE) gefunden. Bitte zuerst installieren."
}

ensure_image() {
  docker image inspect "$IMAGE_NAME" >/dev/null 2>&1 || build_image
}

deploy() {
  start_stack
  wait_healthy
  verify_hash
  check_tunnel
}

mode_install() {
  sync_repo 0
  [[ -f $INSTALL_DIR/docker-compose.yml ]] || die "In $INSTALL_DIR fehlt docker-compose.yml."
  build_image
  configure
  deploy
  print_summary
}

mode_reconfigure() {
  require_installed
  ensure_image
  configure
  deploy
  print_summary
}

mode_update() {
  require_installed
  sync_repo 1
  build_image --pull
  info "Hole das aktuelle cloudflared-Image …"
  compose pull --quiet cloudflared </dev/null
  deploy
  ok "Update abgeschlossen."
  print_commands
}

mode_set_password() {
  require_installed
  ensure_image
  read_env_file
  cfg_from_old
  if [[ -z $(input APP_PASSWORD) ]]; then
    require_tty
  fi
  ask_new_password
  info "Erzeuge Passwort-Hash (argon2id) …"
  make_hash
  write_env
  start_stack --force-recreate app
  wait_healthy
  verify_hash
  ok "Neues Passwort ist aktiv. Alle bisherigen Anmeldungen sind ungültig."
  print_generated_password
}

mode_uninstall() {
  [[ -f $INSTALL_DIR/docker-compose.yml ]] || die "Keine Installation in $INSTALL_DIR gefunden."
  confirm "wol-web wirklich deinstallieren (Container und Image entfernen)?" n || die "Abgebrochen."
  info "Stoppe und entferne die Container …"
  compose down --remove-orphans </dev/null || true
  docker image rm "$IMAGE_NAME" >/dev/null 2>&1 || true
  ok "Container und Image entfernt."
  if (( LOCAL_MODE )); then
    if [[ -f $ENV_FILE ]] && confirm "Konfiguration $ENV_FILE (enthält Tunnel-Token und Passwort-Hash) löschen?" n; then
      rm -f -- "$ENV_FILE"
      ok "$ENV_FILE gelöscht."
    fi
    return
  fi
  if confirm "Installationsverzeichnis $INSTALL_DIR samt Konfiguration löschen?" n; then
    [[ -n $INSTALL_DIR && $INSTALL_DIR != / && -f $INSTALL_DIR/install.sh ]] \
      || die "Unerwartetes Installationsverzeichnis – nichts gelöscht."
    rm -rf -- "$INSTALL_DIR"
    ok "$INSTALL_DIR gelöscht."
  fi
}

# ---------------------------------------------------------------------------
# Ablauf
# ---------------------------------------------------------------------------

parse_args() {
  local arg
  for arg in "$@"; do
    case $arg in
      --update) MODE=update ;;
      --set-password) MODE=set-password ;;
      --reconfigure) MODE=reconfigure ;;
      --uninstall) MODE=uninstall ;;
      -y|--yes) ASSUME_YES=1 ;;
      -h|--help) MODE=help ;;
      *) usage >&2; die "Unbekannte Option: $arg" ;;
    esac
  done
}

# Eingaben aus der Umgebung übernehmen und aus der Umgebung entfernen, damit
# Docker Compose ausschließlich die Werte aus .env verwendet.
capture_inputs() {
  local k
  for k in "${INPUT_KEYS[@]}"; do
    printf -v "IN_$k" '%s' "${!k:-}"
    unset "$k"
  done
  unset PASSWORD_HASH SECRET_KEY
  if [[ -n $(input TUNNEL_TOKEN) && -n $(input TARGET_MAC) && -n $(input APP_PASSWORD) ]]; then
    NONINTERACTIVE=1
  fi
}

main() {
  parse_args "$@"
  if [[ $MODE == help ]]; then
    usage
    return 0
  fi
  capture_inputs
  trap cleanup EXIT
  require_root
  check_os
  check_deps
  locate_repo
  case $MODE in
    install) mode_install ;;
    reconfigure) mode_reconfigure ;;
    update) mode_update ;;
    set-password) mode_set_password ;;
    uninstall) mode_uninstall ;;
  esac
}

main "$@"
