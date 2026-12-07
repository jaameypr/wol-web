# wol-web

Eine kleine Weboberfläche, die einen PC im Heimnetz per **Wake-on-LAN** aufweckt –
von unterwegs, über einen **Cloudflare Tunnel**, ohne offene Ports am Router.
Ein Klick auf den großen Button schickt das Magic Packet; die Seite zeigt an, ob der
PC schon läuft.

- Eine Seite, deutsch, Dark Mode, fürs Handy gemacht, ohne Framework und ohne CDN
- Passwort-Login (argon2id), optional zusätzlich Anmeldung über Cloudflare Access
- Läuft als Docker-Compose-Stack (App + `cloudflared`) auf einem Linux-Rechner im
  selben Netz wie der PC, z. B. einem Raspberry Pi oder Heimserver
- `install.sh` richtet alles mit einem Assistenten ein

## Voraussetzungen

- Debian oder Ubuntu (andere Systeme auf eigene Gefahr) im **selben LAN** wie der Ziel-PC
- Docker mit Compose-Plugin (der Installer bietet die Installation an, falls Docker fehlt)
- Ein Cloudflare-Konto mit eigener Domain
- Am Ziel-PC: Wake-on-LAN im BIOS/UEFI und im Treiber der Netzwerkkarte aktiviert
- Empfohlen: eine feste IP für den Ziel-PC (DHCP-Reservierung im Router), damit die
  Statusanzeige zuverlässig funktioniert

## 1. Cloudflare Tunnel anlegen

1. [Cloudflare Zero Trust](https://one.dash.cloudflare.com) öffnen →
   **Networks → Tunnels → Create a tunnel** → Typ **Cloudflared**.
2. Namen vergeben (z. B. `wol-web`) und speichern.
3. Beim Installationsbefehl den langen **Token** kopieren (beginnt mit `eyJ`).
   Den Connector nicht von Cloudflare aus installieren – das übernimmt `install.sh`.

## 2. Installieren

```bash
curl -fsSL https://raw.githubusercontent.com/jaameypr/wol-web/HEAD/install.sh | sudo bash
```

oder

```bash
git clone https://github.com/jaameypr/wol-web.git
cd wol-web
sudo ./install.sh
```

Der Installer prüft System und Abhängigkeiten, lädt den Code nach `/opt/wol-web`
(bzw. nutzt den geklonten Ordner), baut das Image und fragt dann:

| Frage | Standard | Hinweis |
|---|---|---|
| Tunnel-Token | – | verdeckte Eingabe, der ganze `cloudflared …`-Befehl darf eingefügt werden |
| Gerätename | `Haupt-PC` | erscheint in der Oberfläche |
| MAC-Adresse | – | `AA:BB:…` oder `AA-BB-…` |
| IP-Adresse des PCs | leer | optional, nur für die Statusanzeige |
| Status-Port | `3389` | TCP-Port, an dem erkannt wird, ob der PC läuft (3389 = Remotedesktop) |
| Broadcast-Adresse | automatisch | wird aus der Netzwerkschnittstelle der Standardroute ermittelt |
| App-Port | `8090` | lokaler Port, die App lauscht nur auf `127.0.0.1` |
| Passwort | zufällig | mindestens 10 Zeichen; leer lassen = sicheres Zufallspasswort, wird am Ende einmal angezeigt |
| Session-Tage | `30` | so lange bleibt man angemeldet |
| Cloudflare Access | aus | optional: erlaubte E-Mail, Team-Domain und AUD-Tag |

Am Ende startet der Stack, der Installer wartet auf die App, prüft, dass der
Passwort-Hash unverändert im Container ankommt, und sucht in den Logs von
`cloudflared` nach der Tunnel-Verbindung.

## 3. Hostname und Zugriffsschutz in Cloudflare

1. **Networks → Tunnels →** dein Tunnel **→ Public Hostname → Add**:
   `wake.deinedomain.de` → Service **HTTP** → `localhost:8090` (bzw. dein App-Port).
2. **Dringend empfohlen:** eine Access-Application davorschalten
   (**Access → Applications → Add → Self-hosted**, Hostname `wake.deinedomain.de`,
   Policy *Allow* nur für deine E-Mail-Adresse). Dann erreicht niemand außer dir
   überhaupt die Login-Seite.
3. Optional kann die App den Access-Login direkt übernehmen (kein Passwort mehr nötig):
   `install.sh --reconfigure` ausführen und bei „Cloudflare-Access-Login“ die erlaubte
   E-Mail, die Team-Domain (`meinteam.cloudflareaccess.com`) und den
   **Application Audience (AUD) Tag** der Access-Application eintragen.
   Die App prüft dann das signierte Access-Token (`Cf-Access-Jwt-Assertion`) gegen die
   öffentlichen Schlüssel deines Teams – der E-Mail-Header allein reicht nie.

## Betrieb

```bash
cd /opt/wol-web && docker compose logs -f      # Logs
cd /opt/wol-web && docker compose restart      # Neustart
sudo /opt/wol-web/install.sh --update          # Code aktualisieren und neu bauen
sudo /opt/wol-web/install.sh --set-password    # neues Passwort (beendet alle Anmeldungen)
sudo /opt/wol-web/install.sh --reconfigure     # Einstellungen ändern
sudo /opt/wol-web/install.sh --uninstall       # Container und Image entfernen
```

Bei einem erneuten Aufruf ohne Modus fragt der Installer, ob die vorhandene
Konfiguration **[B]ehalten**, **[Ä]ndern** oder **[N]eu** angelegt werden soll.
`--yes` beantwortet Rückfragen automatisch mit „ja“ (und behält eine vorhandene
Konfiguration).

### Installation ohne Rückfragen

Sind `TUNNEL_TOKEN`, `TARGET_MAC` und `APP_PASSWORD` gesetzt, läuft der Installer
ohne eine einzige Frage. Alle anderen Werte sind optional. Geheimnisse am besten
nicht auf die Kommandozeile schreiben (Shell-History, Prozessliste), sondern in einer
root-Shell verdeckt einlesen:

```bash
sudo -i
read -rs TUNNEL_TOKEN && read -rs APP_PASSWORD && export TUNNEL_TOKEN APP_PASSWORD
TARGET_MAC='AA:BB:CC:DD:EE:FF' TARGET_IP='192.168.1.20' DEVICE_NAME='Gaming-PC' \
  /pfad/zu/wol-web/install.sh
```

| Variable | Bedeutung |
|---|---|
| `TUNNEL_TOKEN`, `TARGET_MAC`, `APP_PASSWORD` | Pflicht für den Lauf ohne Rückfragen; das Passwort wird sofort gehasht und verworfen |
| `DEVICE_NAME`, `TARGET_IP`, `STATUS_PORT`, `BROADCAST_ADDR`, `APP_PORT`, `SESSION_DAYS` | wie im Assistenten |
| `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`, `ALLOWED_EMAIL` | Cloudflare-Access-Login (alle drei oder keiner) |
| `REPO_URL`, `REPO_BRANCH`, `INSTALL_DIR` | Quelle und Zielordner (Standard `/opt/wol-web`) |

Mit gesetztem `APP_PASSWORD` setzt `install.sh --set-password --yes` ein neues Passwort
ohne Rückfrage.

## Sicherheit

- In `.env` steht nur der **argon2id-Hash** des Passworts, nie das Passwort selbst.
  Die Datei gehört root und hat die Rechte `600`. Alle Werte stehen in einfachen
  Anführungszeichen, damit Docker Compose das `$` im Hash nicht interpretiert.
- Der Tunnel-Token gelangt nur in den `cloudflared`-Container, nicht in die App.
- Session-Cookie: signiert, `HttpOnly`, `Secure`, `SameSite=Strict`. Es enthält einen
  Fingerabdruck des Passwort-Hashs – ein neues Passwort beendet alle Sitzungen.
- CSRF-Schutz für alle Formulare und API-Aufrufe (auch den Login).
- Login-Sperre: 5 Fehlversuche pro IP in 15 Minuten, danach HTTP 429.
  Die IP stammt aus `CF-Connecting-IP`. Wecken höchstens einmal alle 10 Sekunden.
- Strenge Security-Header (CSP nur `self`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`).
- Die App lauscht nur auf `127.0.0.1`, läuft im Container als Nicht-root-Benutzer und
  protokolliert jedes Wecken und jeden fehlgeschlagenen Login mit Zeit und IP.

## Entwicklung

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest                         # Unit- und Integrationstests
shellcheck install.sh          # oder: docker run --rm -v "$PWD:/mnt" koalaman/shellcheck:stable install.sh
bash tests/e2e/run.sh          # End-to-End-Test der Installation in debian:bookworm (braucht Docker)
```

Lokal starten (ohne Docker):

```bash
export SECRET_KEY=$(openssl rand -hex 32) TARGET_MAC=aa:bb:cc:dd:ee:ff APP_PORT=8090
export PASSWORD_HASH=$(printf %s 'test-passwort-1' | python -m app.hashpw)
gunicorn --workers 1 --threads 4 --bind 127.0.0.1:8090 'app:create_app()'
```

Das Session-Cookie ist als `Secure` markiert; Browser akzeptieren es über `http://` nur
für `localhost`.

## Lizenz

[MIT](LICENSE)
