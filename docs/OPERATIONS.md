# Installation und Betrieb

## Start und Konfiguration

Windows mit Git, PowerShell und Python 3.11–3.13:

```powershell
.\setup.ps1
.\start.ps1
# Nur auf diesem Rechner erreichbar:
.\start.ps1 -LocalOnly
# Vorhandene vertrauenswürdige APWorlds importieren:
.\setup.ps1 -ImportFrom "C:\ProgramData\Archipelago\custom_worlds"
```

Setup installiert standardmäßig Archipelago 0.6.8 unter `%USERPROFILE%\.ap-yaml-hub`; `-ApVersion` bzw. `-ApHome` ändern dies. Das Setup kann wiederholt werden, verändert dabei aber die AP-Laufzeit; laufende Seeds/Generierungen vorher berücksichtigen. Start bindet standardmäßig `0.0.0.0:8080`; `-Public` bleibt kompatibel, `-Port` wählt einen anderen Port. Die mitgelieferten Installationsskripte sind für Windows/PowerShell. Auf anderen Systemen sind AP-Umgebung und Pfade selbst einzurichten; der Python-Einstieg ist `python -m hub`.

| Variable | Wirkung |
| --- | --- |
| `HUB_DATA` | Separater Datenordner; Standard `data/` im Checkout |
| `AP_HOME`, `AP_SOURCE`, `AP_PYTHON` | AP-Installation, Quellen und geeignete Python-Umgebung |
| `HUB_COOKIE_SECURE=1` | Secure-Cookie für HTTPS; ein vorgeschalteter Server muss TLS bereitstellen |
| `HUB_GENERATE_TIMEOUT` | Laufzeitlimit für den Archipelago-Prozess in Sekunden, Standard 900 |
| `HUB_EXTRACT_TIMEOUT` | Extraktionslimit in Sekunden, Standard 600 |
| `HUB_TRUSTED_APWORLDS=0` | Benutzerdefinierten APWorld-Code sperren; beim Windows-Start `-NoCustomWorlds` benutzen |

Admins und Benutzer mit Vertrauensberechtigung dürfen APWorlds direkt aktivieren. Andere Uploads werden zunächst archiviert und erscheinen in der Adminfreigabe. Bestehende Konten erhalten beim Update die zusätzliche Berechtigung mit Standardwert 0. Admins gelten automatisch als vertrauenswürdig. APWorlds enthalten ausführbaren Python-Code mit Hostrechten. Außerhalb localhost Zugangsdaten über HTTPS transportieren. `HUB_PASSWORD`/`HUB_INVITE_CODE` werden für die Anmeldung nicht mehr verwendet.

## Konten und Wiederherstellung

Neue Benutzer wählen Benutzernamen und eigenes Passwort (1–1024 Zeichen). Nur das erste Konto einer vollständig leeren Benutzerliste erhält Adminrechte. Bei Updates bleiben IDs, Profile, Vorlagen, Mitgliedschaften und bestehende Administratoren erhalten. Wiederholbare additive Migrationen laufen beim Start; vorhandene Altkonten werden nicht durch offene Registrierung übernommen.

Ein bestehendes Konto ohne Passwort lokal einrichten:

```powershell
& "$env:USERPROFILE\.ap-yaml-hub\venv\Scripts\python.exe" -m hub.auth setup-account Manu
```

Den einmaligen persönlichen Code auf `/account/setup` verwenden und eigenes Passwort vergeben. Codes sind 24 Stunden gültig. Der Admin kann weitere Kontocodes ausgeben; für Passwortverlust lokal `python -m hub.auth reset-account BENUTZER`. Vorhandene Benutzer dürfen nicht über `bootstrap-admin` ersetzt werden; dieser ist nur bei leerer Benutzerliste erlaubt.

Passwörter liegen als gesalzene scrypt-Hashes vor. Sitzungen und Einrichtungscodes sind serverseitig nur als Hash gespeichert. Login erneuert Sitzung/CSRF, Logout widerruft die Sitzung; Passwortreset widerruft alle Sitzungen des Kontos. Rollen werden erneut aus SQLite gelesen. Cookies: HttpOnly/SameSite=Lax, Secure konfigurierbar, Sitzungsdauer acht Stunden. Schreibanfragen benötigen CSRF. Login-Limits: zehn Versuche pro Name und 30 pro IP in 15 Minuten; Registrierung/Codeeingabe zehn pro IP. HTTP 429 enthält Retry-After. Ein unbekanntes Konto kann nicht per Registrierung übernommen werden.

## Daten sichern und aktualisieren

`data/` enthält SQLite, den geheimen Cookie-Schlüssel, APWorld-Archive, die Basis-ROMs unter `roms/` sowie Seed-, YAML- und Ausgabedateien. Nie löschen, durch Testdaten ersetzen oder selektiv auf einen veralteten Stand zurücksetzen.

1. Laufende Generatoren abschließen lassen und Hub geordnet stoppen.
2. Den **vollständigen** Datenordner in einen neuen Backupordner kopieren; bei laufender SQLite nur die SQLite-Backup-API statt einer einzelnen DB-Dateikopie verwenden.
3. `main` aktualisieren, Abhängigkeiten bei Bedarf installieren, Hub starten.
4. Anmeldung, Runde, vorhandene Downloads und APWorld-Versionen prüfen. Vor einer Wiederherstellung den aktuellen Stand zusätzlich sichern und Originale/Archive konsistent zusammen restaurieren.

Migrationen laufen additiv beim Start; die gemeinsame Konsole ergänzt lediglich die Kennzeichnung `automatic` an vorhandenen Aufzeichnungsdatensätzen. Bestehende Seed-Einstellungen bleiben erhalten. Code im Arbeitsverzeichnis eines laufenden Servers nur bei kontrolliertem Update ersetzen: alte Python-Prozesse laden Templates und Module sonst möglicherweise aus verschiedenen Ständen. Das Mergen eines PR ist noch kein Neustart eines laufenden Hub-Prozesses.

## Seed-Generierung

Ein Hub pro Datenordner verwaltet die Generierung. Während Archipelago ausgelastet ist, wartet der Build auf die gemeinsame APWorld-Sperre. Host und Admin können wartende und laufende Builds abbrechen. Unter Windows endet der zugehörige Prozessbaum über ein Job Object, auch wenn der Hub-Prozess ausfällt. Bei einem Neustart kennzeichnet der Hub unterbrochene Versuche und bereinigt nach dem Prozessende deren private Arbeitsdateien.

Fehlgeschlagene und abgebrochene Builds bleiben im Seed-Verlauf. „Erneut generieren“ prüft die Voraussetzungen erneut und verwendet die bestätigten Einstellungen für einen neuen Zufallsseed. Das Browserprotokoll zeigt feste Generierungsereignisse. Die Archipelago-Rohausgabe liegt lokal unter `HUB_DATA/sessions/_seeds/<Build-ID>/generator.log` und kann vertrauliche Diagnoseinformationen enthalten.

## Basis-ROMs

Administratoren und als vertrauenswürdig markierte Benutzer können rechtmäßig bereitgestellte Basis-ROMs über die Spielseite hochladen. Administrationsaktionen zum Ersetzen, Löschen und Zuordnen liegen unter **Spiele & APWorlds → ROM-Verwaltung**. Das Uploadlimit beträgt 128 MiB je Datei. Sichere `roms/` und die zugehörigen SQLite-Metadaten gemeinsam und gib solche Backups nur an entsprechend berechtigte Personen weiter.

Der Hub liest die ROM-Formate und Prüfsummen aus der installierten APWorld. Delta-Patches mit deklarierten ROM-Einstellungen und die bekannten Generatoranforderungen der eingebauten Welten werden automatisch erkannt. Einstellungen, die ausschließlich der Spieleclient verwendet, blockieren die Lobby nicht. Für nicht standardisierte Custom APWorlds kann ein Administrator je Version mehrere unterstützte Dateipfade über die APWorld-Einstellungsgruppe, Dateiendungen und geprüfte MD5- oder SHA-256-Werte zuordnen. Optionenabhängige ROM-Anforderungen und fest im APWorld-Code verdrahtete Dateipfade lassen sich nicht allgemein auslesen oder überschreiben.

Der Generator verwendet kompatible Uploads zuerst und kann auf gültige Dateipfade aus der lokalen AP-Konfiguration zurückgreifen. Die benötigten Dateien werden pro Generierung temporär kopiert. Nach einem AP-Update kann die Administration die Optionen und ROM-Anforderungen erneut einlesen.

## Fehlerbehebung

- **AP nicht eingerichtet:** Setup/`AP_SOURCE`/`AP_PYTHON` prüfen; Installationsfehler im Serverlog lesen.
- **APWorld nicht geladen:** Versions-/Importmeldung in der Bibliothek bzw. Administration ansehen. Aktiviert ist nicht gleich erfolgreich importiert. Abhängigkeiten/Versionen müssen zur AP-Laufzeit passen.
- Bei „ROM fehlt“ führt der Link in der Lobby zur Spielseite mit benötigter Region, Revision und Upload. Eine falsche Prüfsumme erfordert einen kompatiblen Dump. Bei „Validierung erforderlich“ sollte ein Administrator die Anforderungen der installierten APWorld prüfen.
- **Generierung fehlt:** alle beigetretenen Teilnehmer müssen ein gültiges Spiel samt Einstellungen besitzen und bereit sein. Versions-/Vorlagenwechsel erfordern erneute Bestätigung.
- **Offizieller Raum pausiert:** Das Öffnen der laufenden Runde löst eine Hintergrundprüfung aus. Gleichzeitige Besucher teilen sich pro Raum maximal zwei Aufweckversuche. Der Hub respektiert die WebHost-Rate-Limits und prüft beim Verbindungsaufbau den Seed. Im automatischen Portmodus übernimmt er einen neu gemeldeten Port.
- **Textverbindung unterbrochen:** tatsächlichen Raum/Port, WS/WSS und Raumpasswort prüfen. Die Diagnose zeigt den Zustand von WebHost-API und Socket. `/hint` wird vom Server autorisiert und ggf. berechnet.
- **Nach einem Update erscheinen weiterhin neue Reader-Beitritte mit `['TextOnly']`:** Den laufenden Hub-Prozess neu starten. Ein Git-Update tauscht Python-Code im laufenden Prozess nicht aus. Der aktualisierte Leser sendet `Tracker` und `ArchipeMANU-Reader`; persönliche Textkonsolen senden weiterhin `TextOnly`.
- **Nach Hub-Neustart:** Der gemeinsame Leser startet nach Ablauf einer eventuell noch bestehenden Prozess-Lease automatisch wieder. Persönliche Befehlsverbindungen entstehen beim nächsten Befehl. Nur bei geschützten Räumen hinterlegt der Host unter „Raumverbindung verwalten · Host“ das gemeinsame Raumpasswort erneut; Passwörter werden nicht gespeichert. Historie bleibt erhalten. Der Hub startet oder stoppt den externen AP-Spielserver nicht.
- **Progression nicht verfügbar:** passende unveränderte APWorld-/AP-Version, Original-YAMLs, Rekonstruktionsnachweis und frisches vollständiges Inventar erforderlich. Alte Seeds und Item-Link-Gruppen liefern keine dynamischen Behauptungen; die verifizierte Itemsuche bleibt nutzbar.

[API/Befehle](reference/API.md), [Progression-Limits](reference/PROGRESSION.md), [Tests](DEVELOPMENT.md).
