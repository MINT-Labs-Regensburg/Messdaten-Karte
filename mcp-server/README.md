# MCP-Server für die Messdaten Karte

Mit diesem [MCP](https://modelcontextprotocol.io)-Server kann ein KI-Assistent (Claude Desktop, Claude Code oder ein anderer MCP-Client) mit einer Messdaten-Karte arbeiten: Projekte anlegen und bearbeiten, Messgrößen verwalten, Messungen auflisten, anlegen, ändern, ausblenden und löschen, Statistiken und Heatmaps auswerten und Daten exportieren.

Der Server spricht ausschließlich die **REST-API** an (`/api`, siehe [`openapi.yaml`](../openapi.yaml)) und nutzt dafür ein **API-Token**. Er greift nicht auf die Datenbank zu. Deshalb gelten Berechtigungen, Validierung, Limits und Live-Updates genau wie in der Weboberfläche: Wer die Karte offen hat, sieht neue Messungen aus dem MCP-Server sofort.

## Einrichtung

1. In der Messdaten-Karte unter **API-Tokens** (`/tokens`) ein Token mit Scope **`full`** erzeugen. Optional lässt es sich auf ein Projekt beschränken und mit einem Ablaufdatum versehen. Ein projektgebundenes Token kann keine Projekte auflisten oder anlegen, alles andere funktioniert auf seinem Projekt.
2. Den MCP-Client so einrichten, dass er den Server mit den Umgebungsvariablen startet (Beispiele unten).

| Variable | Bedeutung |
|---|---|
| `MESSDATEN_URL` | Adresse der Instanz, z. B. `https://karte.example.org`. `/api` wird ergänzt, falls es fehlt. |
| `MESSDATEN_TOKEN` | API-Token mit Scope `full` (Pflicht) |
| `MESSDATEN_TIMEOUT` | Zeitlimit pro Request in Sekunden (Standard 60) |

Das Token gehört in die Konfiguration des MCP-Clients auf dem eigenen Rechner, **nie ins Repository**. Der Server handelt mit allen Rechten des Token-Besitzers. Für Experimente bietet sich ein projektgebundenes Token mit Ablaufdatum an.

Voraussetzung: [uv](https://docs.astral.sh/uv/). Python 3.14 lädt uv bei Bedarf selbst.

### Claude Desktop

In `claude_desktop_config.json` (Einstellungen → Entwickler → Konfiguration bearbeiten):

```json
{
  "mcpServers": {
    "messdaten-karte": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/MINT-Labs-Regensburg/Messdaten-Karte#subdirectory=mcp-server",
        "messdaten-mcp"
      ],
      "env": {
        "MESSDATEN_URL": "https://karte.example.org",
        "MESSDATEN_TOKEN": "mdk_…"
      }
    }
  }
}
```

Mit einem lokalen Checkout statt `uvx`: `"command": "uv"` und `"args": ["run", "--directory", "/pfad/zu/Messdaten-Karte/mcp-server", "messdaten-mcp"]`.

### Claude Code

```bash
claude mcp add messdaten-karte --env MESSDATEN_URL=https://karte.example.org --env MESSDATEN_TOKEN=mdk_… -- uv run --directory /pfad/zu/Messdaten-Karte/mcp-server messdaten-mcp
```

### Streamable HTTP

Standardmäßig spricht der Server über **stdio**. Für Clients, die einen HTTP-Endpunkt erwarten:

```bash
MESSDATEN_URL=https://karte.example.org MESSDATEN_TOKEN=mdk_… uv run messdaten-mcp --transport http
```

Der Endpunkt ist dann `http://127.0.0.1:8765/mcp` (`--port` ändert den Port). Der HTTP-Modus hat **keine eigene Anmeldung**: Jeder, der den Port erreicht, handelt mit dem konfigurierten Token. Deshalb lauscht er standardmäßig nur auf `127.0.0.1`. `--host` nur ändern, wenn der Port anderweitig geschützt ist (z. B. per Reverse Proxy mit Anmeldung).

## Werkzeuge

| Bereich | Werkzeuge |
|---|---|
| Projekte | `list_projects`, `get_project`, `create_project`, `update_project`, `archive_project` ⚠, `unarchive_project` |
| Messgrößen | `list_metrics`, `create_metric`, `update_metric`, `delete_metric` ⚠ |
| Messungen | `list_measurements` (Zeitbereich, Messgröße, Wertebereich, Quelle, Textsuche, Seiten), `create_measurement`, `update_measurement`, `set_measurement_hidden`, `delete_measurement` ⚠ |
| Auswertung | `get_statistics` (Anzahl, Min/Max/Mittel, Standardabweichung, Verlauf pro Stunde/Tag/Woche/Monat), `get_heatmap` (Kriging-Ergebnis mit Hotspot, Coldspot und Mittelwert, auf Wunsch mit vollem Gitter) |
| Export | `export_measurements` (CSV, GeoJSON), `export_map_image` (PNG, JPEG, SVG; PNG/JPEG optional mit Hintergrundkarte) |

⚠ = **destruktiv** und als solches markiert (`destructiveHint`, Beschreibung beginnt mit „DESTRUCTIVE“):

- `archive_project` löscht die Autorennamen **aller** Messungen des Projekts unumkehrbar (Datenschutz); sie kommen auch beim Reaktivieren nicht zurück.
- `delete_metric` löscht die Messgröße mit allen Werten und dazu Messungen, die danach keinen Wert mehr hätten.
- `delete_measurement` löscht eine Messung endgültig; `set_measurement_hidden` ist die umkehrbare Alternative.

Die Werkzeugbeschreibungen sind englisch, weil sie sich an das Sprachmodell richten. Fehler der API kommen mit ihrem maschinenlesbaren Code beim Modell an, z. B. ``API error 422 `point_outside_circle` (field `lat`): …``. Bei Fehlern, die am Token liegen (`insufficient_scope`, `token_project_mismatch`, …), steht ein Hinweis dabei.

Exporte liefern den Inhalt direkt zurück (PNG/JPEG als Bild). Mit `output_path` speichert der Server die Datei stattdessen auf dem Rechner, auf dem er läuft; eine vorhandene Datei überschreibt er nur mit `overwrite=true`.

## Entwicklung

```bash
cd mcp-server
uv sync
uv run ruff format . && uv run ruff check .
uv run pytest            # Teile ohne Backend (gemockter HTTP-Client)
```

Die Werkzeuge selbst testet das Backend gegen die echte App (Test-Datenbank und Test-Redis, siehe [`backend/README.md`](../backend/README.md)): [`backend/tests/test_mcp_server.py`](../backend/tests/test_mcp_server.py). Dafür ist dieses Paket eine Dev-Abhängigkeit des Backends (nicht im Backend-Image).

```bash
cd backend
docker compose -f compose.test.yaml up -d --wait
uv run pytest tests/test_mcp_server.py
```
