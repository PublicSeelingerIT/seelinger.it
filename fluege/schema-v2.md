# Schema-Spezifikation: rundreise-daten-v2.json (Version 2.0)

Dieses Schema definiert das einheitliche Datenformat für die Rundreise-Flug- und Fährkarte auf `seelinger.it` sowie für die monatliche Aktualisierung/Prüfung durch Travis.

## Top-Level-Struktur

```json
{
  "meta": { ... },
  "airports": [ ... ],
  "flights": [ ... ],
  "ferries": [ ... ]
}
```

### 1. `meta` (Objekt)
| Feld | Typ | Beschreibung |
|---|---|---|
| `schema_version` | `string` | Aktuell `"2.0"` |
| `stand` | `string` (ISO-Datum) | Datum der letzten Prüfung, z. B. `"2026-12-24"` |
| `aktueller_flugplan` | `string` | Bezugsflugplan für `betrieb: "aktiv"`, z. B. `"Winterflugplan 2026/27 (25.10.2026 bis 27.03.2027)"` |
| `beschreibung` | `string` | Kurzbeschreibung des Datensatzes |
| `naechste_pruefung` | `string` (ISO-Datum) | Geplantes Datum der nächsten monatlichen Prüfung, z. B. `"2027-01-01"`. Die Prüfung läuft am 1. des Monats; veröffentlicht werden neue Daten erst nach Freigabe. Die Seite zeigt daraus „Nächste Prüfung“. Liegt das Datum in der Vergangenheit, sollte die Seite keinen überholten Termin anzeigen. Optional: fehlt das Feld, entfällt die Anzeige. |

### 2. `airports` (Liste von Flughäfen und Fährhäfen)
| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `code` | `string` | ja | 3-stelliger IATA-Code (z. B. `"BSL"`, `"ARN"`) oder Hafen-Code `"PORT-XXX"` (z. B. `"PORT-TRV"`) |
| `name` | `string` | ja | Deutscher Orts-/Flughafen- bzw. Hafenname |
| `land` | `string` | ja | Land auf Deutsch |
| `lat` | `number` | ja | Breitengrad (WGS84) |
| `lon` | `number` | ja | Längengrad (WGS84) |
| `typ` | `"flughafen" \| "hafen"` | ja | Unterscheidung Flughafen vs. Fährhafen |
| `quelle` | `string \| string[]` | ja | Beleg-URL(s) |
| `status` | `"geprüft" \| "Suchtreffer" \| "unbestätigt"` | ja | Prüfstatus |

### 3. `flights` (Liste ungerichteter Linienflug-Städtepaare, keine Charter)
Jedes Städtepaar kommt höchstens einmal vor (`von < nach` alphabetisch sortiert). Beide Enden liegen in der 78-Flughäfen-Liste.

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `von` | `string` | ja | IATA-Code (alphabetisch erster Endpunkt) |
| `nach` | `string` | ja | IATA-Code (alphabetisch zweiter Endpunkt) |
| `airlines` | `string[]` | ja | Airlines auf dieser Strecke (bei `betrieb: "aktiv"`: im aktuellen Flugplan aktive Airlines; bei `betrieb: "pausiert"`: pausierte/saisonale Airlines) |
| `airlines_pausiert` | `string[]` | ja | Zusätzliche (oder bei `betrieb: "pausiert"` alle) aktuell pausierte Airlines auf diesem Städtepaar; leere Liste `[]`, wenn keine |
| `betrieb` | `"aktiv" \| "pausiert"` | ja | `"aktiv"` = fliegt im aktuellen Flugplan; `"pausiert"` = Linienflug, der aktuell pausiert (z. B. Sommerflug oder zukünftiger Start) |
| `frequenz` | `string \| null` | ja | z. B. `"täglich"`, `"3x/Woche"` – nur wenn belegt, sonst `null` |
| `saison` | `"ganzjährig" \| "Winter" \| "Sommer" \| "saisonal (unklar)"` | ja | Saison-Einordnung soweit belegt |
| `beginnt_am` | `string \| null` | ja | ISO-Datum `"YYYY-MM-DD"` bei Start innerhalb des aktuellen Flugplans, sonst `null` |
| `endet_am` | `string \| null` | ja | ISO-Datum `"YYYY-MM-DD"` bei Ende innerhalb des aktuellen Flugplans, sonst `null` |
| `wieder_ab` | `string \| null` | ja | ISO-Datum `"YYYY-MM-DD"` oder Monat `"YYYY-MM"`, ab dem eine pausierte Strecke wieder fliegt/startet; sonst `null` |
| `quelle` | `string \| string[]` | ja | Primär- oder Suchquelle(n) |
| `status` | `"geprüft" \| "Suchtreffer" \| "unbestätigt"` | ja | `"geprüft"` nur bei Primärquellen-Bestätigung (Airline-/Flughafen-API oder Fahrplan) |

### 4. `ferries` (Liste von Ostsee-Linienfähren)
Eine Zeile pro `(von, nach, reederei)`.

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `von` | `string` | ja | Hafen-Code (`"PORT-..."`) aus `airports` |
| `nach` | `string` | ja | Hafen-Code (`"PORT-..."`) aus `airports` |
| `reederei` | `string` | ja | Name der Reederei |
| `dauer_stunden` | `number \| null` | ja | Überfahrtsdauer in Stunden (nur wenn belegt, sonst `null`) |
| `saison` | `"ganzjährig" \| "Winter" \| "Sommer" \| "saisonal (unklar)"` | ja | Saison-Einordnung |
| `betrieb` | `"aktiv" \| "pausiert"` | ja | `"aktiv"` im aktuellen Winterbetrieb, `"pausiert"` bei reinen Sommerfähren |
| `wieder_ab` | `string \| null` | ja | Datum/Monat der Wiederaufnahme, falls belegt, sonst `null` |
| `quelle` | `string \| string[]` | ja | Beleg-URL(s) |
| `status` | `"geprüft" \| "Suchtreffer" \| "unbestätigt"` | ja | Prüfstatus |

## UI-Filter-Empfehlung für `seelinger.it`
- **Standardansicht:** `betrieb === "aktiv"` anzeigen.
- **Zusatz-Option „Pausierte Strecken zeigen“:** `betrieb === "pausiert"` einblenden (z. B. gestrichelte Linie, Tooltip mit `saison`, `airlines` und `wieder_ab`). Bei aktiven Strecken können optional auch `airlines_pausiert` im Tooltip als Sommer-Ergänzung angezeigt werden.
