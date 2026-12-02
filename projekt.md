# Messdaten Karte

> Legende: **[Entscheidung]** = von Mario festgelegt, **[Vorschlag]** = Annahme von Claude, bitte prüfen.

## Zweck

Messdaten Karte ist eine Fullstack-Webanwendung (FastAPI-Backend, React-Frontend), mit der mehrere Personen gemeinsam **ortsbezogene Messwerte** (z. B. Temperatur, Luftfeuchtigkeit, Feinstaub, Wohlbefinden) in einem **kreisförmigen Zielgebiet** erfassen. Die Messpunkte erscheinen live auf einer Leaflet-Karte; aus ihnen wird pro Messgröße eine **interpolierte Farbkarte (Heatmap)** berechnet, um Hotspots und Coldspots zu sehen.

Typischer Ablauf:

1. Ein angemeldeter Benutzer legt ein **Projekt** an (Name, Mittelpunkt, Radius, Liste der Messgrößen).
2. Er teilt den **Link oder QR-Code** der öffentlichen Karte.
3. Beliebige Personen öffnen die Karte (auch ohne Konto), klicken im Kreis auf die Karte (oder nutzen „Mein Standort“) und tragen Werte ein.
4. Alle offenen Karten aktualisieren sich live; die Heatmap wird neu berechnet.
5. IoT-Geräte (z. B. ESP32) können per API-Token automatisch Messwerte senden.

### Nicht-Ziele [Vorschlag]
- Keine Routen-/Track-Aufzeichnung, nur Punktmessungen.
- Keine native App; mobile Nutzung über responsive Web-App.
- Keine Echtzeit-Skalierung auf tausende gleichzeitige Nutzer (Homelab-Maßstab).

## Technik

| Bereich | Umsetzung |
|---|---|
| Backend | Python 3.14 (3.15 ist noch Alpha), FastAPI, Paketverwaltung mit uv (`backend/pyproject.toml`) |
| Datenbank | PostgreSQL 15 über SQLAlchemy, Migrationen mit Alembic [Vorschlag] |
| Authentifizierung | Session-Cookie (Starlette `SessionMiddleware` o. ä., „Remember me“), Pydantic, Passwort-Hashes via Werkzeug (`generate_password_hash`) |
| Frontend | React mit **Vite** statt Create React App (CRA ist unmaintained) [Entscheidung] |
| Karte | Leaflet / react-leaflet |
| Karten-Kacheln | OpenStreetMap („Straßenkarte“) und Esri World Imagery („Satellit“); Attribution beachten |
| Live-Updates | WebSockets (FastAPI), ein Kanal pro Projekt |
| Interpolation | **Kriging** im Backend (z. B. `pykrige`) [Entscheidung] |
| QR-Codes | Im Frontend mit `qrcode.react` (kein Backend nötig) [Vorschlag] |
| Deployment | Docker Compose: Backend, Frontend (nginx), PostgreSQL; hinter bestehendem Reverse Proxy (`hz-haproxy`) [Entscheidung] |

## Rollen und Berechtigungen

- **Projektrolle**: Ist ein Benutzer einem Projekt hinzugefügt, kann er das Projekt bearbeiten (Einstellungen, Messgrößen, Mitglieder-Moderation). [Vorschlag: Rollen `owner` (Ersteller, kann Mitglieder verwalten und Projekt löschen) und `editor`.]
- **Admin**: verwaltet alle Projekte und Benutzer, kann Benutzer zu Projekten hinzufügen/entfernen und die Registrierung ein-/ausschalten.
- **Anonym** (nicht angemeldet):
  - Projekt *öffentlich + bearbeitbar*: sehen und Messungen hinzufügen.
  - Projekt *öffentlich, nicht bearbeitbar*: nur ansehen.
  - Nicht öffentliche Projekte sind für Anonyme nicht erreichbar (404).
  - Anonyme können keine Projekte erstellen oder bearbeiten.
- **Registrierung**: jeder kann sich registrieren, solange sie aktiviert ist.

| Aktion | Anonym | Angemeldet (kein Mitglied) | Projektmitglied | Admin |
|---|---|---|---|---|
| Öffentliches Projekt ansehen | ✔ | ✔ | ✔ | ✔ |
| Messung hinzufügen (bearbeitbar) | ✔ | ✔ | ✔ | ✔ |
| Eigene Messung ändern/löschen | ✔ (Edit-Token) | ✔ | ✔ | ✔ |
| Fremde Messung ausblenden/löschen | ✘ | ✘ | ✔ | ✔ |
| Projekt anlegen | ✘ | ✔ | ✔ | ✔ |
| Projekt bearbeiten | ✘ | ✘ | ✔ | ✔ |
| Benutzer verwalten, Registrierung steuern | ✘ | ✘ | ✘ | ✔ |

## Authentifizierung

**[Entscheidung]** Die öffentliche Kartenansicht ist ohne Login erreichbar; Projektverwaltung, Profil und Admin-Bereich erfordern Login (der frühere Satz „Frontend nur für angemeldete Benutzer“ galt nur für diesen Verwaltungsbereich).

- Login setzt ein Session-Cookie (`HttpOnly`, `Secure`, `SameSite=Lax`); „Remember me“ verlängert die Laufzeit.
- CSRF-Schutz für cookie-authentifizierte, zustandsändernde Requests [Vorschlag: Double-Submit-Token oder Origin-Prüfung].
- Login-Rate-Limit gegen Brute-Force [Vorschlag].
- **API-Tokens** [Entscheidung]: Benutzer erzeugen Tokens für externe Anwendungen und IoT-Geräte.
  - Zwei Scopes: `measurements:write` (einfach für Sensoren) und `full` (voller API-Zugriff mit den Rechten des Benutzers).
  - Optional auf ein Projekt beschränkbar [Vorschlag].
  - Übertragung per `Authorization: Bearer <token>`; in der DB nur als Hash gespeichert, Klartext wird einmalig bei Erstellung angezeigt.
  - Widerruf, Name, „zuletzt benutzt“ in der UI.

## Datenmodell (Entwurf) [Vorschlag]

- **User**: id, Benutzername (eindeutig), Passwort-Hash, `is_admin`, erstellt am.
- **Project**: id, Slug (für Link), Name, Mittelpunkt (lat/lon), Radius (m), `is_public`, `is_editable`, Ersteller.
- **ProjectMember**: Project, User, Rolle.
- **Metric** (Messgröße, frei pro Projekt) [Entscheidung]: Name, Einheit, Typ (Zahl oder Skala, z. B. 1–10 für Wohlbefinden), Min/Max (Plausibilitätsgrenzen), Farbskala, Reihenfolge.
- **Measurement**: id, Project, lat/lon, Zeitstempel (Server-Zeit; bei API optional vom Gerät), Autor (User, API-Token oder anonym), optionaler Name/Notiz, `hidden`, `edit_token_hash` (für anonyme Änderung).
- **MeasurementValue**: Measurement, Metric, Wert. (Eine Messung = ein Punkt mit mehreren Werten.)
- **ApiToken**: User, Name, Hash, Scope, optional Project, zuletzt benutzt, widerrufen.
- **Setting**: u. a. `registration_enabled`.

## Messungen

- **Eintragen** [Entscheidung]: Klick auf die Karte oder Button „Mein Standort“ (Geolocation); ein Formular erfasst mehrere Messgrößen gleichzeitig plus optionalem Namen/Notiz. Auf dem Handy bedienbar.
- **Validierung serverseitig** [Entscheidung]: Punkt muss im Projektkreis liegen; Wert muss innerhalb der Min/Max-Grenzen der Messgröße liegen; Typprüfung. Verstöße → 422.
- **Spam-Schutz** [Entscheidung/Vorschlag]: Plausibilitätsgrenzen und Kreisprüfung (beschlossen); Projektmitglieder können Messungen ausblenden oder löschen (beschlossen); zusätzlich einfaches Rate-Limit pro IP für anonyme Eintragungen [Vorschlag, nicht gewählt, aber günstig].
- **Anonyme Änderung** [Entscheidung]: Beim Anlegen erhält der Browser einen zufälligen Edit-Token (localStorage); damit kann die Person ihre Messung kurz ändern oder löschen. Zeitfenster z. B. 15 min [Vorschlag].

## Zeitleiste und Replay [Entscheidung]

- Jede Messung hat einen Zeitstempel; die Heatmap kann für einen **frei wählbaren Zeitbereich** berechnet werden („von … bis …“, plus Schnellwahl wie letzte Stunde/Tag).
- Der gewählte Zeitbereich ist **immer sichtbar als Kontext** in der Oberfläche und Teil der API-Abfrage und der URL (teilbar).
- **Replay**: Zeitschieberegler mit Play/Pause, der die Karte schrittweise durch den Zeitbereich führt (Fenster fester Breite, das über den Bereich gleitet, oder kumulativ; Modus wählbar [Vorschlag]).
- Live-Updates fügen neue Messungen nur dann sichtbar hinzu, wenn sie in den gewählten Zeitbereich fallen.

## Heatmap / Kriging

- Berechnung im Backend pro Messgröße und Zeitbereich; Ergebnis als Gitter (Werte pro Zelle) oder als gefärbtes Overlay, das Leaflet über die Karte legt, begrenzt auf den Projektkreis.
- Kriging braucht mindestens einige Punkte (Vorschlag: ab 4–5; darunter nur Punktdarstellung oder IDW-Fallback) und kann bei identischen Koordinaten oder konstanten Werten fehlschlagen: diese Fälle abfangen.
- Mehrere Messungen am selben Ort aggregieren (Mittelwert) [Vorschlag].
- Ergebnisse cachen, Neuberechnung bei neuen Messungen entprellen (z. B. höchstens alle paar Sekunden pro Projekt+Messgröße), damit WebSocket-Updates das Backend nicht überlasten.
- Farbskala je Messgröße mit Legende (Min/Max, Einheit).

## Live-Updates

- WebSocket-Kanal pro Projekt; Server sendet Ereignisse: Messung hinzugefügt/geändert/ausgeblendet/gelöscht, Projekt geändert.
- Heatmap wird bei Ereignissen vom Client neu angefordert (oder Server schickt neues Gitter) [Vorschlag: Client holt neu, einfacher].
- Anonyme Verbindungen nur für öffentliche Projekte; Reconnect mit automatischem Nachladen.

## API (Grobentwurf) [Vorschlag]

- `POST /api/auth/login`, `/logout`, `/register`; `GET /api/me`
- `GET/POST /api/projects`, `GET/PATCH/DELETE /api/projects/{id|slug}`
- `GET/POST /api/projects/{id}/measurements?from=&to=`, `PATCH/DELETE …/{mid}`
- `GET /api/projects/{id}/heatmap?metric=&from=&to=`
- `WS /api/projects/{id}/ws`
- `GET/POST/DELETE /api/tokens`
- Admin: `/api/admin/users`, `/api/admin/settings`
- OpenAPI-Doku automatisch über FastAPI; IoT-Beispiel (curl und ESP32-Snippet) in der Doku.

## Frontend-Seiten [Vorschlag]

- `/` Login/Startseite, `/register`
- `/p/{slug}` öffentliche Karte (Kartenwechsel Straße/Satellit, Messgrößen-Auswahl, Zeitleiste, Eintragen-Formular, QR/Link teilen)
- `/projects` eigene Projekte, `/projects/{id}/settings` (Kreis auf Karte setzen, Messgrößen, Mitglieder, Sichtbarkeit, Moderation)
- `/tokens` API-Tokens, `/admin` Benutzer, Projekte, Registrierung

## Betrieb und Qualität [Vorschlag]

- Docker Compose mit Healthchecks, Volumes für Postgres, Konfiguration über Umgebungsvariablen (`DATABASE_URL`, `SECRET_KEY`, …); keine Secrets im Repository.
- Reverse Proxy muss WebSockets durchreichen; HTTPS erforderlich (Geolocation und `Secure`-Cookies).
- Erster Admin wird per Umgebungsvariable oder CLI-Befehl angelegt.
- Backups: `pg_dump` bzw. Anbindung an den bestehenden PBS.
- Tests: pytest für Backend (Berechtigungsmatrix, Validierung, Kriging-Randfälle), Playwright oder Vitest für zentrale Frontend-Flows.
- Datenschutz: keine IP-Speicherung außer kurzfristig für Rate-Limits; Hinweis, dass Notiz/Name öffentlich sichtbar sind.

## Sprache [Entscheidung]

Oberfläche zweisprachig **Deutsch + Englisch** (z. B. `react-i18next`). Alle Texte von Anfang an in Übersetzungsdateien, keine hartkodierten Strings. Sprache nach Browser-Einstellung, manuell umschaltbar; API-Fehlermeldungen als Fehlercodes, die das Frontend übersetzt.

## Export [Entscheidung]

Vor jedem Export wählt der Nutzer, **welche Daten** enthalten sein sollen (Messgrößen, Zeitbereich, ausgeblendete Messungen ja/nein, Notizen/Namen ja/nein).

| Format | Inhalt | Stufe |
|---|---|---|
| CSV | Messungen, ein Wert pro Zeile oder Spalte je Messgröße | 1 |
| GeoJSON | Messpunkte mit Werten und Zeit als Properties | 1 |
| Kartenbild mit Heatmap | bevorzugt **SVG ohne Pixelgrafik** (Kriging-Gitter wird zu gefüllten Konturflächen/Isobandenpolygonen vektorisiert, z. B. mit `contourpy`/d3-contour); Hintergrundkarte nicht als Pixelkachel einbettbar → SVG zeigt Heatmap, Kreis, Messpunkte, Legende, Maßstab, optional ohne Basiskarte. Ist ein Basiskarten-Hintergrund gewünscht, Export als **PNG/JPEG mit vom Nutzer einstellbarer Auflösung** (Breite/Höhe oder DPI) | 1 |
| Gerendertes Video des Heatmap-Verlaufs | Replay-Zeitbereich als Video (z. B. MP4/WebM via ffmpeg, Server-seitig als Hintergrundjob) | **spätere Ausbaustufe** |

Hinweis [Vorschlag]: Bildexport läuft im Backend (Matplotlib/eigener SVG-Writer) oder im Browser; das Backend ist für das spätere Video ohnehin nötig und liefert reproduzierbare Ergebnisse, daher dort. Esri-/OSM-Kacheln haben Nutzungsbedingungen: Satellit-Export nur falls zulässig prüfen, Attribution im Bild.

## Projekt-Lebenszyklus [Entscheidung]

Projekte können **archiviert** werden (kein Ablaufdatum). Ein archiviertes Projekt bleibt gemäß Sichtbarkeit lesbar, nimmt aber keine Messungen mehr an (auch nicht per API) und kann von Mitgliedern wieder aktiviert werden. Löschen bleibt Owner/Admin vorbehalten. **[Entscheidung]** Beim Archivieren werden die personenbezogenen Daten entfernt: Der Autorenname (`author_name`) aller Messungen des Projekts, auch ausgeblendeter, wird geleert. Das ist unumkehrbar, auch beim Reaktivieren kommen die Namen nicht zurück; Messwerte und Notizen bleiben. Die Oberfläche fragt deshalb vor dem Archivieren nach.

## Messgrößen im Formular [Entscheidung]

Das Eintragen-Formular zeigt **immer alle Messgrößen** des Projekts; einzelne Werte dürfen leer bleiben (mindestens ein Wert nötig).

## Limits [Entscheidung]

- Projektradius maximal **5 km**, maximal **5.000 Messungen pro Projekt**; beides per Umgebungsvariable konfigurierbar.
- Bei großen Mengen (Kriging skaliert schlecht) Punkte vor der Berechnung auf ein Raster aggregieren oder eine Teilmenge nutzen [Vorschlag]; Berechnung mit Timeout.

## Registrierung [Entscheidung]

Registrierung mit **Benutzername + Passwort**, keine E-Mail, kein SMTP. Passwort-Reset nur durch einen Admin. Mindestanforderung an Passwörter und Rate-Limit beim Login [Vorschlag]. Der Datenmodell-Eintrag *User* hat entsprechend keine E-Mail-Pflicht (Benutzername eindeutig).

## Backend-Umsetzung (Stand 2026-11-19)

Festlegungen aus der Implementierung (Code in `backend/app/`, Start: `uvicorn app.main:create_app --factory`):

- **Async** durchgehend: SQLAlchemy `AsyncSession` mit psycopg3, `async def`-Endpoints; Kriging und Bildexport laufen per `asyncio.to_thread`. **[Entscheidung]**
- **Sessions**: signiertes Cookie (itsdangerous) mit Benutzer-ID, `session_version`, CSRF-Token und „remember“-Flag; ohne „Remember me“ ein Browser-Session-Cookie (serverseitig max. 12 h), mit 30 Tagen. Passwortänderung/-reset und Sperren erhöhen `session_version` und machen alle Cookies sofort ungültig. **[Entscheidung: signiertes Cookie]**
- **CSRF**: Header `X-CSRF-Token` ist Pflicht für zustandsändernde Requests mit Session-Cookie (nicht für Bearer-Tokens und nicht für anonyme Requests). WebSocket mit Cookie nur vom eigenen Origin (oder `ALLOWED_ORIGINS`).
- **Berechtigungen**: Nicht sichtbare Projekte liefern 404. Mitglieder und Admins dürfen immer Messungen hinzufügen (auch bei öffentlichen, nicht bearbeitbaren Projekten, z. B. für IoT); alle anderen nur bei *öffentlich + bearbeitbar* (sonst 403 `project_not_editable`). Archivierte Projekte lehnen jede Änderung an Messungen mit 409 `project_archived` ab (Moderation inklusive).
- **API-Tokens**: `measurements:write` darf nur Messungen anlegen (und `GET /me`); `full` hat die Rechte des Benutzers, aber ohne Token-Verwaltung (nur per Session). Projektgebundene Tokens funktionieren nur auf ihrem Projekt, nicht kontoweit. `measured_at` ist nur mit Token erlaubt (nicht in der Zukunft, 1 min Toleranz).
- **Mitglieder hinzufügen**: `GET /projects/{project}/members/candidates?q=…&limit=…` liefert Owner/Admin die aktiven Benutzer, die noch kein Mitglied sind (nur `id` und `username`, Teilstring-Suche ohne Groß-/Kleinschreibung, Standard 20, höchstens 50). Die vollständige Benutzerliste unter `/admin/users` bleibt Admins vorbehalten.
- **Letzter Owner/Admin** kann nicht entfernt, herabgestuft oder gesperrt werden (409 `last_owner` / `last_admin`).
- **Messgröße löschen** entfernt auch Messungen, die danach keinen Wert mehr hätten. Änderungen an Messgrößen senden `project.updated` (Clients laden das Projekt neu).
- **Heatmap**: Die Punkte beeinflussen sich über das ganze Gebiet (Variogramm-Reichweite mindestens Kreisdurchmesser), damit es abseits der Punkte keine „Standardfläche“ aus dem Mittelwert gibt; ab 15 Punkten wird das Variogramm aus den Daten angepasst, sofern die Reichweite dafür taugt. Die **Farbskala ist dynamisch**: Standard `bounds=auto` (kleinster/größter Messwert im Zeitbereich, Interpolation darauf beschnitten); `bounds=metric` nutzt die festen Grenzen der Messgröße. Mittelung identischer Orte (1 m), IDW-Fallback bei Fehlern des Kriging, konstante Werte → konstantes Gitter, Verdichtung auf ein 30×30-Raster ab `HEATMAP_MAX_POINTS`, gemeinsamer Cache in Redis mit Entprellung (`HEATMAP_MIN_INTERVAL_S`) und Ablaufzeit (`HEATMAP_CACHE_TTL_S`); eine Redis-Sperre sorgt dafür, dass pro Ergebnis nur ein Worker rechnet, die anderen warten darauf. Timeout `HEATMAP_TIMEOUT_S` (Status `failed`); die Berechnung läuft danach weiter und füllt den Cache.
- **Mehrere Worker** (`WEB_CONCURRENCY`): Gemeinsamer Zustand liegt in **Redis** (`REDIS_URL`, Pflicht). **Rate-Limits** (Login, Registrierung, anonyme Messungen) als Sliding Window in einem Sorted Set, Prüfen und Zählen atomar per Lua-Skript. **Live-Ereignisse** über Redis Pub/Sub (Kanal pro Projekt); jeder Worker stellt an seine eigenen WebSocket-Verbindungen zu, auch das Trennen (Projekt privat oder gelöscht) läuft so. Der erste Admin wird auch bei gleichzeitig startenden Workern genau einmal angelegt. **[Entscheidung]** Hinter einem Reverse Proxy `--proxy-headers` und `--forwarded-allow-ips` setzen, damit die Client-IP stimmt.
- **Export**: CSV (mit Schutz vor Formel-Injection) und GeoJSON; SVG (reine Vektorgrafik, ohne Hintergrundkarte) sowie PNG/JPEG mit wählbarer Auflösung **und Hintergrundkarte** (OpenStreetMap oder Esri-Satellit). Der Server lädt dafür die Kacheln (höchstens `EXPORT_MAX_TILES`, 2 parallele Verbindungen, Cache, User-Agent aus `TILE_USER_AGENT`) und fügt die Quellenangabe ins Bild ein; Maßstab und Legende sind enthalten. Ist der Kachelserver nicht erreichbar, antwortet der Export mit 502 `basemap_unavailable`. SVG mit `basemap` ≠ `none` → 422 `basemap_not_supported`. Video noch nicht umgesetzt.
- **Statistik** (`GET /projects/{project}/stats`): pro Messgröße Anzahl, Min, Max, Mittelwert, Standardabweichung (Grundgesamtheit), erste und letzte Messung sowie ein Verlauf mit Anzahl/Min/Max/Mittel pro Intervall (`interval` = `hour`, `day` Standard, `week`, `month`; Grenzen in UTC, leere Intervalle fehlen). Filter wie bei den Messungen (`metric` mehrfach, `from`/`to`, `include_hidden` nur für Mitglieder/Admin); aggregiert wird per SQL. Gedacht für den MCP-Server, nutzbar auch fürs Frontend. **[Entscheidung]**
- **Erster Admin**: `ADMIN_USERNAME`/`ADMIN_PASSWORD` beim Start (legt nur an, falls nicht vorhanden) oder `python -m app.cli create-admin <name>`.
- **Deployment** (`compose.yaml`, Variablen in `.env.example`): `db` (Postgres 15, Volume `pgdata`), `redis` (ohne Persistenz und ohne Port nach außen, `maxmemory` mit `volatile-lru`), `backend` (Image aus `backend/Dockerfile`, führt beim Start `alembic upgrade head` aus, läuft als Nicht-Root mit read-only Dateisystem) und `frontend` (nginx aus `frontend/Dockerfile`, liefert die Vite-App und proxyt `/api` inkl. WebSocket). Das Frontend läuft im Compose-Profil `frontend` (`docker compose --profile frontend up -d --build`); ohne Profil starten nur Datenbank und Backend (API lokal auf `127.0.0.1:8000`). Der Reverse Proxy (`hz-haproxy`) terminiert HTTPS und leitet auf den Frontend-Port (Standard `127.0.0.1:8080`) weiter; WebSocket-Upgrade muss durchgereicht werden.
- **Tests**: laufen gegen eine Wegwerf-Postgres-Datenbank und eine Wegwerf-Redis (`backend/compose.test.yaml`, Ports 55432 und 56379); das Schema entsteht per Alembic-Migration, die Redis wird vor jedem Test geleert. Mehrere Worker werden mit zwei App-Instanzen an derselben Redis getestet.

## Frontend-Umsetzung (Stand 2026-11-19)

Code in `frontend/` (React 18, Vite, TypeScript), Entwicklung und Tests siehe `frontend/README.md`. Gestaltung laut Design-Konzept (Salbei/Blatt hell, Nachtwald dunkel, Heatmap-Skalen „Erde–Himmel“ und „Wald“).

- **Seiten**: `/` Startseite mit Login und öffentlichen Karten, `/register`, `/p/:slug` Karte, `/projects` (Liste), `/projects/new`, `/projects/:id/settings`, `/tokens`, `/profile`, `/admin`.
- **Karte** (Leaflet): Straße (OSM) und Satellit (Esri, mit Hinweis auf höheren Datenverbrauch) mit Attribution; Heatmap als Bild-Overlay aus dem Kriging-Gitter; Messpunkte nach Messgröße eingefärbt; die **Farbskala entsteht dynamisch aus dem kleinsten und größten Messwert** im gewählten Zeitbereich (Legende, Punkte, Heatmap und Messgrößen-Karten zeigen denselben Bereich, auch während des Replays); Klick in den Kreis oder „Mein Standort“ öffnet das Eintragen-Formular (Handy: Sheet unten, Desktop: Seitenpanel).
- **Zeitbereich** (Schnellwahl oder eigene Grenzen) und gewählte Messgröße stehen in der URL (`?r=week`, `?from=…&to=…`, `?m=<id>`) und sind teilbar. **Replay** mit Play/Pause und Schieberegler, Modus „gleitendes Fenster“ oder „kumulativ“, ein Schritt pro Sekunde (Heatmap wird entprellt neu angefordert).
- **Live**: WebSocket pro Projekt mit automatischem Wiederverbinden (Backoff) und Nachladen nach Verbindungsabbruch; neue Messungen erscheinen nur, wenn sie in den gewählten Zeitbereich fallen. Die Heatmap wird bei Ereignissen vom Client neu angefordert.
- **Anonyme Änderung**: Der Edit-Token wird im Browser (localStorage) gespeichert und nur innerhalb des Änderungsfensters verwendet; angemeldete Autoren und Mitglieder dürfen jederzeit ändern.
- **Messgebiet** (Anlegen und Einstellungen): Mittelpunkt per Karte, Koordinatenfeldern oder Standort; der Radius per Regler (10-m-Schritte) oder Zahlenfeld (beliebige ganze Meter von 1 bis `limits.max_radius_m`). Gültige Eingaben übernimmt der Kreis sofort; bei ungültigen erscheint ein Hinweis, begrenzt bzw. verworfen wird erst beim Verlassen des Felds oder mit Enter.
- **Mitglieder hinzufügen** (Einstellungen): Ein Klick in das Namensfeld zeigt die aktiven Benutzer, die noch kein Mitglied sind; beim Tippen wird entprellt gesucht. Ein Eintrag aus der Liste übernimmt den Namen, freie Eingabe bleibt möglich.
- **Texte**: ausschließlich in `src/i18n/de.json` und `en.json` (Test prüft Vollständigkeit und Gleichheit beider Sprachen); API-Fehler kommen als Codes und werden übersetzt. Sprache nach Browser, umschaltbar.
- **Datenschutz/Verbrauch**: Schriften werden selbst ausgeliefert (keine Google-Fonts-Anfrage); Seiten mit Karte, Einstellungen und Admin werden erst bei Bedarf geladen; Dunkelmodus folgt dem System und ist umschaltbar.
- **Export**: Dialog für CSV, GeoJSON, SVG, PNG und JPEG; es wird gewählt, welche Daten enthalten sein sollen (Messgrößen, Zeitbereich, Ausgeblendete, Namen/Notizen). PNG/JPEG standardmäßig mit Straßenkarte (Satellit oder ohne Karte wählbar).

## MCP-Server (Stand 2026-12-02)

Code in `mcp-server/` (Paket `messdaten_mcp`, offizielles `mcp`-Python-SDK 2.x), Einrichtung in `mcp-server/README.md`.

- **Eigenes Paket statt Teil des Backends** **[Entscheidung]**: Der Server läuft beim Nutzer (Token bleibt auf dessen Rechner), das Backend-Image bleibt ohne MCP-Abhängigkeiten, Releases sind entkoppelt. Er spricht nur die REST-API mit einem Bearer-Token an, nie die Datenbank; Berechtigungen, Validierung, Limits und Live-Ereignisse gelten damit unverändert.
- **Konfiguration** über Umgebungsvariablen: `MESSDATEN_URL`, `MESSDATEN_TOKEN` (Scope `full`, optional projektgebunden), `MESSDATEN_TIMEOUT`. Keine Secrets im Repository.
- **Transport** **[Entscheidung]**: stdio (Standard) und optional Streamable HTTP (`--transport http`, Standard `127.0.0.1:8765/mcp`). HTTP hat keine eigene Anmeldung, jeder Aufrufer handelt mit dem konfigurierten Token; deshalb nur lokal, außer der Port ist anderweitig geschützt.
- **Werkzeuge**: Projekte (auflisten, lesen, anlegen, bearbeiten, archivieren, reaktivieren), Messgrößen (auflisten, anlegen, bearbeiten, löschen), Messungen (auflisten mit Zeitbereich und Filtern, anlegen, bearbeiten, ausblenden, löschen), Statistik, Heatmap, Export als CSV/GeoJSON und Kartenbild (PNG/JPEG/SVG). Mitgliederverwaltung und endgültiges Löschen von Projekten bietet der Server bewusst nicht an.
- **Filter beim Auflisten**: Den Zeitbereich filtert die API; Messgröße, Wertebereich, Quelle und Textsuche (Notiz, Name) filtert der MCP-Server auf den gelesenen Seiten und liest weiter, bis genug Treffer da sind (Cursor der API wird durchgereicht).
- **Heatmap** wird für das Modell verdichtet: Status, Methode, Punktzahl, Wertebereich, Hotspot und Coldspot (Wert und Koordinate der Gitterzelle) und Gittermittel; das volle Gitter nur auf Wunsch.
- **Destruktive Werkzeuge** sind per `destructiveHint` markiert und ihre Beschreibung beginnt mit „DESTRUCTIVE“: `archive_project` (löscht alle Autorennamen unumkehrbar), `delete_metric`, `delete_measurement`.
- **Fehler** der API gehen mit Status, `code`, Meldung und Feldern an das Modell (``API error 422 `point_outside_circle` (field `lat`): …``), bei Token-Problemen mit Hinweis.
- **Exporte** kommen direkt zurück (PNG/JPEG als Bild) oder werden mit `output_path` auf dem Rechner des MCP-Servers gespeichert (kein Überschreiben ohne `overwrite`).
- **Tests**: Die Werkzeuge laufen in `backend/tests/test_mcp_server.py` über das MCP-Protokoll (In-Memory-Client) gegen eine zweite App-Instanz an derselben Test-Datenbank und Test-Redis (Berechtigungen, Token-Scopes, Validierung, destruktive Aktionen, Live-Ereignis); dafür ist das Paket eine Dev-Abhängigkeit des Backends. Teile ohne Backend testet `mcp-server/tests` mit gemocktem HTTP-Client.

## CI und Release (Stand 2026-11-19)

GitHub Actions in `.github/workflows/`:

- **`ci.yml`** läuft bei **jedem Push auf einen Branch und jedem Pull Request**: Backend (`ruff format --check`, `ruff check`, `pytest` gegen eine Postgres-15-Testdatenbank und eine Redis als Service-Container, inklusive der MCP-Werkzeuge), MCP-Server (`ruff`, `pytest`), Frontend (`npm run typecheck`, `npm test`, `npm run build`) und ein Probebau beider Docker-Images (ohne Veröffentlichung) samt Prüfung von `compose.yaml`. Ein neuer Push bricht den laufenden Lauf desselben Branches ab.
- **`release.yml`** startet bei einem Versions-Tag (`v1.2.0`, Vorabversion `v1.2.0-rc.1`): zuerst dieselben Tests (über `workflow_call`), dann werden beide **Docker-Images für `linux/amd64` und `linux/arm64`** gebaut und nach GHCR veröffentlicht, danach legt der Workflow das **GitHub Release** mit automatisch erzeugten Notizen an (Vorabversionen als „Pre-release“; existiert das Release schon, weil es über die Oberfläche angelegt wurde, bleibt es unverändert).
- **Images**: `ghcr.io/<besitzer>/messdaten-karte-backend` und `…-frontend`, Tags `1.2.3`, `1.2`, `1` und `latest`. Veröffentlicht wird ausschließlich bei Versions-Tags, nie bei einem Push auf einen Branch. `latest` wird ausdrücklich gesetzt (`flavor: latest=false` plus `type=raw,value=latest`) und zeigt immer auf das neueste Release; Vorabversionen bekommen nur ihren eigenen Tag.
- **Release erstellen**: `git tag v1.2.0 && git push origin v1.2.0` oder auf GitHub „Draft a new release“ mit neuem Tag. Nach dem ersten Lauf die Pakete einmalig unter „Packages“ auf öffentlich stellen, falls der Server ohne Anmeldung ziehen soll.
- **Betrieb mit den Images**: in `compose.yaml` statt `build:` das passende `image: ghcr.io/<besitzer>/messdaten-karte-backend:1.2.0` bzw. `…-frontend:1.2.0` eintragen (oder per Override-Datei) und `docker compose pull && docker compose up -d`.

## Offene Fragen

Keine mehr aus der ersten Runde. Neue Punkte bei Bedarf hier ergänzen.
