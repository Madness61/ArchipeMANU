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
| `HUB_BACKUP_DIR` | Lokales Backup-Verzeichnis. Standard `<HUB_DATA>/_backups/`. Ein eigener Speicherort muss außerhalb der Daten-, Projekt- und AP-Installationsverzeichnisse liegen. |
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

## Datensicherung

Unter **Admin → System & Datensicherung** stehen Build, Startzeit, aktive Generierungen, Systemzustand und vorhandene Sicherungen. **Datensicherung erstellen** startet einen Hintergrundjob. Warte auf **Erfolgreich abgeschlossen** und prüfe den Eintrag **Geprüft**. Unter **Details** kannst du die Integrität erneut prüfen oder die Sicherung nach Bestätigung löschen.

Der Hub sichert beide SQLite-Datenbanken über die SQLite-Backup-API und kopiert die zugehörigen Dateien. Konsolenaufzeichnung und Fortschrittsdaten können währenddessen in SQLite weitergeschrieben werden. Die Sicherung enthält den Stand des Snapshots. Bei wartenden oder laufenden Generierungen und bei überlappenden Änderungen an Runden-, ROM-, APWorld- oder Optionsdateien bricht der Sicherungsversuch ab. Warte, bis die Dateioperation abgeschlossen ist, und starte den Versuch erneut. Externe Spielserver bleiben erreichbar. Verwende einen Hub-Prozess je Datenverzeichnis.

- Enthalten sind Konten, Rollen, Vorlagen und importierte Original-YAMLs, Profile/Favoriten, Lobby- und Rundendaten, Fortschritt, Konsolenjournal, DeathLinks, Statistik, Anleitungen, der Cookie-Schlüssel und Datenbank-Snapshots. Dazu gehören die historischen Seed-Snapshots, fertigen Seed- und Patchdateien, verwalteten APWorld-Archive, hochgeladenen ROMs und ihre Metadaten.
- Archipelago-Einstellungen (`host.yaml`, `options.yaml`) werden auch aus den erkannten externen Einstellungsverzeichnissen aufgenommen. Manuell installierte APWorld-Dateien in `AP_SOURCE/custom_worlds` und das zugehörige Hub-Synchronisationsmanifest sind ebenfalls enthalten. Für anderweitig referenzierte lokale ROM-Dateien und einen extern betriebenen AP-Spielserver sind eigene Sicherungen erforderlich.
- Temporäre Generierungs-/ROM-/Prozessverzeichnisse, unvollständige Seed-Ausgaben, unterbrochene Uploads, Extraktionszwischenstände, Python-/Testartefakte und der Backup-Ordner werden ausgelassen. Historische YAMLs, Logs und fertige Progressionsdateien bleiben erhalten. SQLite-Journaldateien sind durch den Snapshot abgedeckt.
- Die Sicherung ist ein Archiv der Hub-Daten. Stelle die passende Archipelago-Version, Python-Umgebung, Abhängigkeiten und lokale Umgebungsvariablen separat bereit. Historische Seeds können andere Archipelago- oder APWorld-Versionen benötigen.
- Das Archiv enthält vertrauliche Daten. Verwalte es lokal im Benutzerkonto des Hub-Prozesses. Eine Sicherung auf einem separaten, geschützten Laufwerk schützt auch bei Ausfall der Datenplatte. Der Hub verwendet ein privates Verzeichnis pro Sicherung und lehnt Pfadumleitungen ab. Für Windows verwende ein lokales Laufwerk mit Dateiberechtigungen, zum Beispiel NTFS.

Das fertige Archiv liegt unter `<HUB_BACKUP_DIR>/<Sicherungs-ID>/archipemanu-backup.zip`. Das Manifest enthält Format, Versionen, Datenbereiche und SHA-256-Prüfsummen. Eine bestandene Prüfung bestätigt Archiv, SQLite und wesentliche Dateiverweise. Ein Wiederherstellungstest umfasst zusätzlich den Start und die Nutzung einer isolierten Kopie. Beginne eine Sicherung manuell, bevor du den Hub aktualisierst.

### Host-Übergabe und Rückübernahme (Windows)

1. Vereinbart einen Umschaltzeitpunkt. Notiert den laufenden Hub-Commit, die Archipelago-Version sowie die verwendeten HTTPS-, Port- und APWorld-Vertrauenseinstellungen unter **Admin → System & Datensicherung** bzw. aus der Startkonfiguration. Der externe AP-Spielserver und dessen Spielstand haben einen eigenen Lebenszyklus. Diese Anleitung überträgt den Hub.
2. Der Kollege klont den passenden Hub-Stand und führt im Checkout den folgenden Befehl aus. Git, der Windows-Python-Launcher und Python 3.11–3.13 müssen installiert sein. Gebt die Version vom bisherigen Host an. Das Skript richtet Archipelago per `setup.ps1` in einem **neuen** privaten Verzeichnis außerhalb des Checkouts ein. Standardziel ist `%USERPROFILE%\ArchipeMANU-Host`. Mit `-Target` ist ein anderer neuer Ordner auf einem lokalen NTFS-Laufwerk möglich. Verwendet denselben Zielpfad bei beiden Aufrufen.

   ```powershell
   .\host-transfer.ps1 -ApVersion 0.6.8
   ```

3. Der Kollege gibt den angezeigten **öffentlichen** age-Schlüssel über einen authentifizierten Kanal an den bisherigen Host. Die Datei `transfer-identity.txt` bleibt privat auf dem Zielrechner. Der bisherige Host aktualisiert bei einer bestehenden Installation die Hub-Abhängigkeiten aus `requirements.txt` und startet den aktualisierten Hub. Stoppt Schreibzugriffe und pausiert die Spieleraktivität für die letzte Sicherung. Wartet auf laufende Jobs. Im Adminbereich **Host-Übergabe** den öffentlichen Schlüssel einfügen. Die separate ROM-Bestätigung nur bei erlaubter Weitergabe aktivieren. Ohne Bestätigung fehlen die hochgeladenen ROM-Dateien und ihre Bibliothekszuordnungen auf dem Ziel. Archivierte Seeds, Patches und YAMLs bleiben enthalten. Extern konfigurierte ROMs bei Bedarf separat am Ziel bereitstellen.
   Meldet der Hub beim Transfer ohne ROMs eine unbekannte Datei, prüft den angegebenen Pfad. Lagert manuell abgelegte Dateien vor der Übergabe außerhalb von `HUB_DATA`. Seed-ZIPs und APWorld-Archive werden unverändert mitgegeben. Prüft selbst gepackte Archive vor der Weitergabe.
4. Nach **Erfolgreich abgeschlossen** den alten Hub stoppen. Nur die angezeigte Datei `transfer-<ID>/host-transfer.age` aus dem Backup-Verzeichnis privat übertragen. Die angezeigte SHA-256-Prüfsumme separat direkt vom bisherigen Host bestätigen lassen. Die normale ZIP-Sicherung, Schlüssel und Datenverzeichnisse gehören weder in Git noch in Issues oder PRs.
5. Der Kollege importiert die Datei und gibt auf Nachfrage die bestätigte Prüfsumme ein. Das Skript entschlüsselt im privaten Zielverzeichnis, prüft Manifest, Dateiinhalte, SQLite-Verweise und die installierte AP-Version. Es übernimmt manuelle APWorlds in die vorbereitete Laufzeit. Abweichende vorhandene APWorld-Dateien und ein vorhandener Restore-Ordner führen zum Abbruch. Bei einer falschen AP-Version eine neue Installation unter einem anderen Zielpfad vorbereiten und den Transfer für deren Schlüssel wiederholen.

   ```powershell
   .\host-transfer.ps1 -Archive "E:\Uebergabe\host-transfer.age"
   ```

6. Die gesicherten AP-Einstellungen liegen, soweit vorhanden, unter `restored\ap-config\settings-*`. Überprüft darin lokale ROM-, Ausgabe- und sonstige Dateipfade und übernehmt benötigte Einstellungen bewusst in die neue Installation. Beim nächsten Hub-Start werden gecachte ROM-Suchpfade neu ermittelt. Prüft auch externe Serveradressen und die Erreichbarkeit aus dem neuen Netz. In derselben PowerShell lokal starten, sobald der alte Host offline ist. Nur geprüfte APWorlds aus einem vertrauenswürdigen Transfer ausführen. Für gesperrte Custom-Worlds zusätzlich `-NoCustomWorlds` verwenden. Anmeldung, Runden, einen Seed-Download, Konsolenjournal und ROM-Status prüfen. Erst danach mit der vorgesehenen HTTPS-/Netzkonfiguration freigeben.

   ```powershell
   .\host-transfer.ps1 -Start -LocalOnly
   ```

   Für spätere Starts verwendet derselbe Befehl auch in einer neuen PowerShell den importierten Datenstand. Nach der lokalen Abnahme für den Netzwerkbetrieb:

   ```powershell
   .\host-transfer.ps1 -Start
   ```

7. Für die **Rückübernahme** die Schritte mit vertauschten Rollen ausführen. Auf dem ursprünglichen Rechner ein neues `-Target` und dessen neuen öffentlichen Schlüssel verwenden. Der aktuell aktive Host erstellt einen frischen Transfer mit allen zwischenzeitlichen Änderungen. Es gibt keine Zusammenführung zweier aktiver Datenstände. Bis zur Abnahme bleibt der letzte Stand auf dem vorherigen Rechner als Rückfallkopie erhalten. Nach Abnahme alte Transferdateien, Schlüssel und Rückfallkopien gemäß der vereinbarten Aufbewahrungsfrist lokal entfernen.

### Isoliert wiederherstellen

1. Warte auf laufende Generierungs- und Backup-Jobs. Stimme eine mögliche Unterbrechung der Hub-Konsole mit aktiven Runden ab und stoppe den Hub geordnet. Lasse die externen Spielserver laufen.
2. Kopiere den vollständigen aktuellen Datenordner samt Cookie-Schlüssel und eventuellen SQLite-Journaldateien in einen geschützten, separaten Ordner. Bewahre ihn als Rückfallstand auf. Sichere auch die verwendeten Archipelago-Einstellungen.
3. Wähle die gewünschte Sicherungs-ID. Prüfe das Archiv mit dem lokalen Befehl und stelle es in ein neues Verzeichnis wieder her. Der Befehl prüft das Format, alle Dateihashes, beide SQLite-Datenbanken und ihre wesentlichen Dateiverweise.

   ```powershell
   python -m hub.restore_backup "E:\ArchipeMANU-Backups\<ID>\archipemanu-backup.zip"
   python -m hub.restore_backup "E:\ArchipeMANU-Backups\<ID>\archipemanu-backup.zip" --extract-to "C:\Restore\Probe-ArchipeMANU"
   ```

4. Verwende das extrahierte Unterverzeichnis `data` als vollständigen Datenstand. Prüfe bei Bedarf `data/schemas/index.json` unter `rom_host_paths.settings`, um die externen Einstellungsdateien unter `ap-config/settings-*` den ursprünglichen Speicherorten zuzuordnen. Setze deren Einstellungen und manuelle APWorlds in einer separaten, kompatiblen Archipelago-Installation wieder ein. Prüfe Pfade und Vertrauensfreigaben vor Custom-APWorld-Ausführung.
5. Stelle zum Test `HUB_DATA` auf die Kopie und `AP_SOURCE` und `AP_PYTHON` auf die Testumgebung. Starte lokal auf einem freien Port. Prüfe Konten, Vorlagen, APWorlds, ROM-Zuordnungen, Original-YAMLs, Seed-Downloads, Konsole und Statistiken. Verwende ausschließlich Testverbindungen. Eine isolierte App-Instanz ohne die Hintergrundaufzeichnung lässt sich mit `python -m flask --app "hub.app:create_app()" run --host 127.0.0.1 --port 8081` starten.
6. Stoppe den Test-Hub. Wenn der Test erfolgreich war, übernimm den zusammengehörigen Datenordner kontrolliert und prüfe beim regulären Start Build, Anmeldung und wesentliche Rundenfunktionen. Bewahre den bisherigen Datenstand bis zur Abnahme auf.

## Kontrolliert aktualisieren

1. Prüfe unter **System & Datensicherung** aktive Generierungen, Backup-Status und den **laufenden Build**. **Lokalen Git-Stand vergleichen** prüft bei Bedarf den aktuellen Checkout. Git bleibt dabei lokal.
2. Berücksichtige laufende Spielrunden, erstelle eine aktuelle Sicherung und überprüfe deren Integrität.
3. Stoppe den Hub geordnet. Prüfe `git status --short --branch`. Bewahre lokale Änderungen bewusst auf. Aktualisiere anschließend `main` mit `git pull --ff-only origin main`.
4. Aktualisiere Abhängigkeiten bei Bedarf in der vorgesehenen Python-Umgebung. Führe `setup.ps1` für einen geplanten Wechsel der Archipelago-Installation oder -Version aus.
5. Starte den Hub mit den gewohnten Startparametern und prüfe, ob die angezeigte Build-Version dem erwarteten Commit entspricht.

Die Build-Anzeige beschreibt den Stand beim Prozessstart. Ein Checkout während des Betriebs kann später geladene Templates, Module oder andere Dateien verändern. Aktualisiere den Checkout erst nach dem Stopp. Der Hub verwaltet weder das Update noch den Neustart externer Spielserver.

## Seed-Generierung

Ein Hub pro Datenordner verwaltet die Generierung. Während Archipelago ausgelastet ist, wartet der Build auf die gemeinsame APWorld-Sperre. Host und Admin können wartende und laufende Builds abbrechen. Unter Windows verwaltet ein Job Object den zugehörigen Prozessbaum, auch wenn der Hub-Prozess ausfällt. Bei einem Neustart kennzeichnet der Hub unterbrochene Versuche und bereinigt nach dem Prozessende deren private Arbeitsdateien.

Die Rundenvorschau prüft die wirksamen Lobby-YAMLs in einem privaten Archipelago-Probelauf. Sie verwendet denselben Prozessschutz wie die Generierung und gibt die gemeinsame AP-Sperre frei, wenn eine Seed-Generierung Vorrang erhält. Sicherungen enthalten die fertigen Vorschauzahlen unter `check_previews/`. Der private Arbeitsordner `check_previews/_work/` ist ausgenommen.

Fehlgeschlagene und abgebrochene Builds bleiben im Seed-Verlauf. „Erneut generieren“ prüft die Voraussetzungen erneut und verwendet die bestätigten Einstellungen für einen neuen Zufallsseed. Das Browserprotokoll zeigt feste Generierungsereignisse. Die Archipelago-Rohausgabe liegt lokal unter `HUB_DATA/sessions/_seeds/<Build-ID>/generator.log` und kann vertrauliche Diagnoseinformationen enthalten.

### Windows-Python

Mit Microsoft-Store-Python 3.13.14 war ein vom Generator gestarteter Kindprozess außerhalb des vorgesehenen Windows Job Objects nachweisbar. Ein solcher Kindprozess kann einen Abbruch oder ein Zeitlimit überleben. Die Administration warnt, wenn dieselbe Prüfung mit dem konfigurierten `AP_PYTHON` einen Kindprozess außerhalb des Jobs findet. CPython 3.13.14 als reguläres Windows-Paket hat den Prozessbaumtest und die isolierten Generator-Abbruchtests bestanden.

Verwende eine reguläre [CPython-Installation](https://www.python.org/downloads/windows/) der unterstützten Reihe 3.11–3.13. Lege die AP-Umgebung in einem separaten `AP_HOME` an. `setup.ps1 -Python <python.exe>` wählt den Interpreter zum Anlegen einer neuen Umgebung, bestehende Umgebungen werden weiterverwendet.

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
