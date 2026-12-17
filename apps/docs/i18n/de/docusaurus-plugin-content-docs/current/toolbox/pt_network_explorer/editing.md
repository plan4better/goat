---
description: "Bearbeiten Sie ein ÖPNV-Netz im ÖPNV-Netz-Explorer: Haltestellen anlegen und verschieben, neue Linien zeichnen, Haltestellen entlang einer Linie hinzufügen und entfernen, Linienwege umleiten, Takt, Fahrzeiten und Betriebszeit ändern, Fahrten bearbeiten und die Bearbeitungen im Bundle speichern."
sidebar_position: 1
---

# Netz bearbeiten

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
  <Video src={require('/img/toolbox/pt_network_explorer/pt_network_explorer_editing.mp4').default} alt="Ein Netz im ÖPNV-Netz-Explorer bearbeiten" />
</div>

Im [Explorer](./pt_network_explorer.md) können Sie ein ÖPNV-Netz auch direkt auf der Karte bearbeiten: **Ändern Sie Haltestellen, Linien, Fahrpläne und Fahrten, sehen Sie, was jede Änderung an Fahrten, Fahrzeugen und Betriebskosten bewirkt, und speichern Sie das Ergebnis im Bundle.**

## 1. Erklärung

Jede Bearbeitung folgt denselben Schritten:

1. **Bearbeitung vornehmen** mit einem Werkzeug oder einer Aktion auf der Karte oder in einem Dialog. Bis sie angewendet ist, ist sie ein **Entwurf**: Die Karte zeigt eine Vorschau, und die **Anwenden-Leiste** im rechten Panel zeigt, was sie ändert und kostet.
2. **Anwenden.** Sie kommt in die **Liste der Bearbeitungen** der Sitzung, wo Sie sie rückgängig machen und wiederholen können.
3. **Speichern.** `Speichern` schreibt die Bearbeitungen der Sitzung in das Bundle selbst, keine Kopie. Bis dahin sieht niemand sonst sie; danach erhalten alle im Projekt und alle Indikatoren, die das Bundle nutzen, das bearbeitete Netz.

Die Bearbeitungen halten den Fahrplan stimmig: Eine eingefügte Haltestelle erhält auf jeder Fahrt eine Zeit, eine neue Linie wird nach den Geschwindigkeiten des Netzes getaktet, und ein neuer Takt verschiebt, ergänzt oder entfernt ganze Fahrten. Siehe [Technische Details](#4-technische-details).

:::info

Sie können ein Netz bearbeiten, wenn Sie **Bearbeitungsrechte** an seinem Bundle haben: Es gehört Ihnen, oder es ist mit `Bearbeiter`-Zugriff mit Ihnen geteilt (siehe [Teams & Mitglieder](../../sharing/sharing.md)). Die Bearbeitungswerkzeuge erscheinen, sobald das Netz einschließlich der Fahrpläne geladen ist. Mit `Betrachter`-Zugriff ist der Explorer eine reine Ansicht.

:::

## 2. Anwendungsbeispiele

- Eine Haltestelle für ein neues Wohngebiet zu einer Linie hinzufügen und sehen, wie viele Fahrten dort halten und was das kostet.
- Eine neue Buslinie mit Fahrplan zeichnen und ihre Jahreskosten mit denen einer bestehenden Linie vergleichen.
- Eine Linie in der Morgenspitze alle 5 Minuten fahren lassen und sehen, wie viele Fahrzeuge mehr sie braucht.
- Eine Straßenbahnlinie über ihre letzte Haltestelle hinaus zu einer neuen Endhaltestelle verlängern.
- Eine Buslinie um eine gesperrte Straße herumführen, ohne ihren Fahrplan zu ändern.
- Eine Netzvariante speichern und ihre [ÖV-Güteklassen](../accessibility_indicators/oev_gueteklassen.md) oder [Einzugsgebiete](../accessibility_indicators/catchments.md) mit denen des ursprünglichen Netzes vergleichen.

## 3. Wie bearbeitet man das Netz?

### <img src={require('/img/icons/explorer/edit-bar.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Die Bearbeitungsleiste {#die-bearbeitungsleiste}

Die **Bearbeitungsleiste** liegt oben auf der Karte und hat zwei Zeilen:

- **Werkzeuge**, immer sichtbar: für Bearbeitungen am Netz als Ganzes, etwa eine Haltestelle oder Linie anlegen.
- **Aktionen**, sichtbar, sobald Sie eine Linie, Haltestelle oder Fahrt auf der Karte auswählen: für Bearbeitungen an dieser Linie, Haltestelle oder Fahrt.

**Werkzeuge**

| Werkzeug | Taste | Funktion |
|----------|-------|----------|
| `Auswählen` | V | Eine Linie, Haltestelle oder Fahrt auswählen, um ihre Aktionen anzuzeigen. Eine ausgewählte Haltestelle ziehen, um sie zu verschieben. |
| `Haltestelle` | S | Auf die Karte klicken, um eine Haltestelle, Station oder einen Eingang anzulegen. |
| `Linie` | L | Haltestellen der Reihe nach auf der Karte auswählen, um eine Linie anzulegen. |
| `Einrasten` | | Standardmäßig an: Neue und geänderte Linienwege von Bus-, O-Bus- und Straßenbahnlinien folgen den Straßen. |
| `Rückgängig`, `Wiederholen` | Strg+Z, Strg+Y | Die letzte Bearbeitung rückgängig machen oder wiederholen (auf einem Mac ⌘Z, ⇧⌘Z). |
| Anzahl der Bearbeitungen | | `Keine Bearbeitungen` oder die Anzahl der Bearbeitungen. Öffnet die [Liste der Bearbeitungen](#liste-der-bearbeitungen-speichern-und-verwerfen). |

**Aktionen**

Klicken Sie mit `Auswählen` auf die Karte, um die Aktionen anzuzeigen von:

- einer **Linie**: `Haltestellen bearbeiten`, `Verlauf bearbeiten`, `Angebot` und `Eigenschaften`;
- einer **Haltestelle**: `Eigenschaften` und, wenn sie an der ausgewählten Linie liegt, `Aus Linie … entfernen`;
- einer **Fahrt** (im rechten Panel geöffnet): `Angebot` und `Duplizieren`.

Ein Rechtsklick zeigt dieselben Aktionen als Menü. Um eine Haltestelle, Linie oder Fahrt zu löschen, nutzen Sie die rote Schaltfläche in ihrem Dialog `Eigenschaften` oder `Fahrtenangebot`. In `Haltestellen bearbeiten` oder `Verlauf bearbeiten` zeigt die Zeile der Aktionen stattdessen den Modus, mit `Fertig` zum Verlassen.

Ein grauer Hinweis unter der Leiste sagt, was als Nächstes zu tun ist.

### <img src={require('/img/icons/explorer/stops.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Haltestellen, Stationen und Eingänge {#haltestellen-stationen-und-eingänge}

#### Haltestelle, Station oder Eingang anlegen

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Wählen Sie das Werkzeug <code>Haltestelle</code> und klicken Sie auf die Karte. Klicken Sie erneut oder ziehen Sie die Markierung, um sie zu verschieben.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Füllen Sie die Felder im rechten Panel aus:<ul><li><code>Name</code>: erforderlich.</li><li><code>Typ</code>: <code>Haltestelle oder Steig</code> (Standard), <code>Station</code> oder <code>Eingang oder Ausgang</code>.</li><li><code>Rollstuhl</code>: <code>Unbekannt</code>, <code>Barrierefrei</code> oder <code>Nicht barrierefrei</code>; in einer Station <code>Von der Station übernehmen</code>.</li><li><code>Station</code>: optional für eine Haltestelle oder einen Steig (<code>Keiner Station zugeordnet</code>), erforderlich für einen Eingang.</li><li><code>In dieser Station</code>, für eine Station: ihre Haltestellen oder Steige. Klicken Sie auf der Karte auf Haltestellen, die noch keiner Station zugeordnet sind, oder suchen Sie unter <code>Haltestelle oder Steig hinzufügen</code>; das × entfernt eine.</li><li><code>Lage</code>: die angeklickte Position als Breite und Länge; geben Sie eine andere ein, um sie zu verschieben.</li></ul></div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Klicken Sie auf <code>Haltestelle anlegen</code>, <code>Station anlegen</code> oder <code>Eingang anlegen</code>.</div>
</div>

Eine neue Haltestelle ist `Nicht bedient`, bis Sie sie unter [Haltestellen bearbeiten](#haltestellen-bearbeiten) zu einer Linie hinzufügen.

#### Eigenschaften einer Haltestelle bearbeiten

Wählen Sie die Haltestelle aus und wählen Sie `Eigenschaften`, um `Name`, `Station`, `Rollstuhl` oder `Lage` zu ändern; der `Typ` ist fest. Klicken Sie auf `Anwenden`. Eine Feldänderung und eine Verschiebung sind getrennte Bearbeitungen: Wenden Sie die eine an, bevor Sie die andere vornehmen.

#### Haltestelle verschieben

Ziehen Sie eine ausgewählte Haltestelle, oder geben Sie in ihren `Eigenschaften` eine neue `Lage` ein. Ihre Fahrten behalten ihre Zeiten, und die Linienwege beiderseits werden durch den neuen Ort neu gezeichnet, mit `Einrasten` entlang der Straßen. Stationen lassen sich nicht verschieben; verschieben Sie stattdessen ihre Haltestellen.

#### Haltestelle, Station oder Eingang löschen

Klicken Sie in den `Eigenschaften` der Haltestelle auf das rote `Haltestelle löschen`, `Station löschen` oder `Eingang löschen`. Die rote Karte zeigt die `Betroffene Linien` und bei einer Station die mitgelöschten `Betroffene Haltestellen oder Steige` und `Betroffene Eingänge oder Ausgänge`.

Fahrten fahren an einer gelöschten Haltestelle vorbei und behalten ihre übrigen Zeiten. Die Löschung wird abgelehnt, wenn eine Fahrt weniger als zwei Halte behielte oder an einem Halt ohne Zeit beginnen oder enden würde.

### <img src={require('/img/icons/explorer/lines.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Linien {#linien}

#### Linie anlegen

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Wählen Sie das Werkzeug <code>Linie</code>. Das rechte Panel zeigt <code>Neue Linie</code>.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Klicken Sie die Haltestellen der Linie der Reihe nach auf der Karte an oder suchen Sie sie unter <code>Haltestelle hinzufügen</code>. Das × neben einer Haltestelle entfernt sie.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Geben Sie einen <code>Kurzname</code> oder <code>Langname</code> ein und wählen Sie das <code>Verkehrsmittel</code> (Standard <code>Bus</code>). Optional legen Sie eine <code>Farbe</code> (sechs Hex-Ziffern) und, wenn das Netz mehrere Unternehmen hat, das <code>Verkehrsunternehmen</code> fest.</div>
</div>

<div class="step">
  <div class="step-number">7</div>
  <div class="content">Klicken Sie auf <code>Fahrplan konfigurieren</code>, um den <code>Fahrplan-Assistent</code> zu öffnen:<ul><li>Kreuzen Sie unter <code>Verkehrstage</code> die Verkehrstage an, an denen die Linie fährt, und klicken Sie auf <code>Weiter</code>.</li><li>Legen Sie für jedes Muster <code>Erste Abfahrt</code>, <code>Letzte Abfahrt</code> und einen <code>Takt</code> je Verkehrszeit fest (leer übernimmt den angezeigten Standardwert). Klicken Sie auf <code>Fertig</code>.</li></ul></div>
</div>

<div class="step">
  <div class="step-number">8</div>
  <div class="content">Prüfen Sie <code>Fahrten</code> und <code>Fahrzeit</code> und klicken Sie auf <code>Linie erstellen</code>.</div>
</div>

Die Linie fährt in beide Richtungen über dieselben Haltestellen, getaktet nach der Durchschnittsgeschwindigkeit des Netzes für ihr Verkehrsmittel. Mit `Einrasten` folgen Bus-, O-Bus- und Straßenbahnlinien den Straßen; andere Verkehrsmittel fahren gerade von Haltestelle zu Haltestelle.

#### Eigenschaften einer Linie bearbeiten

Wählen Sie die Linie aus und wählen Sie `Eigenschaften`, um `Kurzname`, `Langname`, `Beschreibung`, `Verkehrsmittel`, `Verkehrsunternehmen`, `Farbe` oder `Textfarbe` zu ändern, und klicken Sie auf `Anwenden`. Ein anderes Verkehrsmittel oder Unternehmen ändert auch die Betriebskosten der Linie, da andere Kostensätze gelten.

#### Haltestellen bearbeiten

Wählen Sie eine Linie aus und wählen Sie `Haltestellen bearbeiten`. Die zweite Zeile der Leiste zeigt eine Richtungsauswahl für die zu bearbeitende Richtung oder Variante und `Fertig`. Dann:

- **Klicken Sie auf die Linie zwischen zwei Haltestellen** für:
  - `Bestehende Haltestelle einfügen`: eine Haltestelle in der Liste oder auf der Karte wählen und auf `Haltestelle zur Linie hinzufügen` klicken.
  - `Neue Haltestelle anlegen`: an dieser Stelle eine Haltestelle anlegen; das Hinzufügen zur Linie folgt als zweite Bearbeitung.
  - `Fahrzeit ändern`: den Dialog [Fahrtenangebot](#angebot-takt-fahrzeit-betriebszeit-und-geschwindigkeit) für diesen Abschnitt öffnen.
- **Klicken Sie auf eine Haltestelle der Linie** für:
  - `Linie verlängern`, an der ersten oder letzten Haltestelle: Haltestellen dahinter hinzufügen und auf `Linie verlängern` klicken. Über die letzte Haltestelle hinaus legen Sie auch das `Neues Fahrtziel` fest.
  - `Linie hier enden lassen` oder `Linie hier beginnen lassen`: die Haltestellen dahinter entfallen.
  - `Haltestelle aus Linie entfernen`: Die Fahrten fahren vorbei; die Haltestelle selbst bleibt.

Eine eingefügte Haltestelle erhält auf jeder Fahrt eine Zeit nach ihrer Lage zwischen ihren Nachbarn. Der Linienweg wird durch sie neu gezeichnet, sofern sie nicht schon darauf liegt.

Um den Modus zu verlassen, klicken Sie auf `Fertig` oder drücken Esc. Sobald Sie darin eine Bearbeitung angewendet haben, verlässt ihn auch ein Klick auf die Karte abseits der Linie.

#### Verlauf bearbeiten

Wählen Sie eine Linie aus, wählen Sie `Verlauf bearbeiten` und ziehen Sie die Linie, um sie zwischen den Haltestellen beiderseits umzuleiten. Erneut ziehen fügt Punkte hinzu, Doppelklick auf einen Punkt entfernt ihn. Das Panel zeigt, wie viel `länger` oder `kürzer` der Linienweg wird.

`Linienweg umleiten` wendet die Umleitung an: Haltestellen und Zeiten bleiben unverändert. Mit `Einrasten` folgen Bus-, O-Bus- und Straßenbahnlinien den Straßen durch die Punkte.

#### Linie löschen

Klicken Sie in den `Eigenschaften` der Linie auf das rote `Linie löschen`. Die Karte zeigt die `Gelöschte Fahrten` und `Gelöschte Linienwege`. Werden einige Haltestellen von keiner anderen Linie bedient, kreuzen Sie das Feld darunter an (zum Beispiel `3 ungenutzte Haltestellen löschen`), um sie mitzulöschen.

### <img src={require('/img/icons/explorer/service.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Angebot: Takt, Fahrzeit, Betriebszeit und Geschwindigkeit {#angebot-takt-fahrzeit-betriebszeit-und-geschwindigkeit}

Wählen Sie eine Linie aus und wählen Sie `Angebot`. Wählen Sie unter `Was ändern`:

- `Takt`: einen `Neu`-Takt je Verkehrszeit, neben dem Takt von `Jetzt`. Leere Verkehrszeiten bleiben, wie sie sind.
- `Fahrzeit`: die Minuten zwischen den Haltestellen, `ganztags` oder in einer Verkehrszeit. Spätere Haltestellen verschieben sich um denselben Betrag.
- `Betriebszeit`: eine neue `Erste Abfahrt` oder `Letzte Abfahrt`.
- `Geschwindigkeit`: `Langsamer (−) oder schneller (+)` um einen Prozentsatz, `ganztags` oder in einer Verkehrszeit.

Wählen Sie die `Richtung`, klicken Sie auf `Nächste`, kreuzen Sie die `Verkehrstage` an, für die die Änderung gilt (die am Datum des Explorers verkehrenden sind bereits angekreuzt), und klicken Sie auf `Vorschau`. Die Anwenden-Leiste zeigt `Fahrten am Tag` und `Fahrzeuge in der Spitze` vorher und nachher sowie die Kosten; `Bearbeiten` führt zurück zum Dialog.

Eine Angebotsänderung gilt für alle Varianten der Richtung. Ein Takt lässt sich nur innerhalb der Betriebszeit der Linie festlegen: Damit sie früher oder später fährt, ändern Sie die `Betriebszeit`.

### <img src={require('/img/icons/explorer/trips.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Fahrten {#fahrten}

Öffnen Sie eine Fahrt im rechten Panel, zum Beispiel per Klick auf ein Fahrzeug oder eine Abfahrt. Ihre Aktionen sind:

- `Angebot`: ihre `Fahrzeit` Haltestelle für Haltestelle, unter `Betriebszeit` ihre Abfahrt an der ersten Haltestelle (die ganze Fahrt verschiebt sich) oder ihre `Geschwindigkeit` ändern. Das rote `Fahrt löschen` löscht sie.
- `Duplizieren`: die Fahrt mit einer neuen `Abfahrt an der ersten Haltestelle` kopieren.

### <img src={require('/img/icons/explorer/preview.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Vorschau und Anwenden {#vorschau-und-anwenden}

Während Sie eine Bearbeitung vornehmen, zeigt die Karte eine Vorschau: neue Linienwege gepunktet in der Farbe der Linie, ersetzte Teile blass. Die **Anwenden-Leiste** im rechten Panel zeigt:

- die Bearbeitung und was sie ändert, zum Beispiel `Rathaus zu 42 hinzugefügt (→ Hauptbahnhof)` und `120 Fahrten · Zeit automatisch, 2 Min. nach der vorherigen Haltestelle`;
- `Anwenden auf`, bei Bearbeitungen an einer Linie: die Fahrten, für die sie gilt (siehe [Anwenden auf](#anwenden-auf));
- bei einer Löschung eine rote Karte mit dem, was mitgelöscht wird; bei einer Angebotsänderung die Änderung von `Fahrten am Tag` und `Fahrzeuge in der Spitze`;
- die jährliche `Änderung` der `Betriebskosten`, zum Beispiel `≈ +12.300 € pro Jahr`, nach den [Einstellungen](./pt_network_explorer.md#einstellungen) des Explorers;
- `Abbrechen` und die Schaltfläche, die die Bearbeitung anwendet, etwa `Haltestelle zur Linie hinzufügen` oder `Fertig`, bei einer Löschung in Rot.

Ist die Bearbeitung nicht möglich, bleibt die Schaltfläche grau, und eine Meldung sagt, warum, zum Beispiel `Eine Linie braucht mindestens zwei Haltestellen.` Fehler in einem Feld erscheinen unter dem Feld.

Der Dialog `Eigenschaften` einer Haltestelle oder Linie wendet seine Änderungen direkt mit `Anwenden` an, ohne die Anwenden-Leiste.

`Abbrechen` oder Esc verwirft den Entwurf, ebenso ein Werkzeugwechsel, ein anderes geöffnetes Element oder das Aufheben der Auswahl. Angewendete Bearbeitungen bleiben.

### <img src={require('/img/icons/explorer/apply-to.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Anwenden auf {#anwenden-auf}

Bearbeitungen, die Haltestellen einer Linie hinzufügen, entfernen oder umleiten, können gelten für:

- eine **Variante** (`Kurzläufer`, `Express` oder `Linienast`), wenn eine in der Richtungsauswahl gewählt ist;
- eine **Richtung**, zum Beispiel `→ Hauptbahnhof`;
- `Ganze Linie`: beide Richtungen, in der Gegenrichtung zwischen denselben zwei Haltestellen.

An einer Station gilt eine Bearbeitung auch für Fahrten, die an ihren anderen Haltestellen oder Steigen halten.

Jede Option zeigt ihre Anzahl an Fahrten. Optionen, deren Fahrten dort nicht halten, sind ausgegraut (`Keine ihrer Fahrten hält hier`). Das Verschieben oder Löschen einer Haltestelle gilt immer für alle ihre Linien (`Haltestelle, alle Linien`).

### <img src={require('/img/icons/explorer/edits.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Liste der Bearbeitungen, speichern und verwerfen {#liste-der-bearbeitungen-speichern-und-verwerfen}

Klicken Sie auf die Anzahl der Bearbeitungen in der Bearbeitungsleiste, um die `Bearbeitungen` der Sitzung zu öffnen, die neueste zuerst:

- jede Bearbeitung mit ihrer Änderung und ihren Kosten; ein Klick zeigt sie auf der Karte;
- `Rückgängig` an der neuesten Bearbeitung;
- `Änderung der Betriebskosten`: die Summe der jährlichen Kosten der Bearbeitungen;
- `Verwerfen`: alle Bearbeitungen nach einer Rückfrage rückgängig machen;
- `Speichern`: alle Bearbeitungen in das Bundle schreiben.

Nach dem Speichern bleibt der Explorer geöffnet, und die Bearbeitungen lassen sich nicht mehr rückgängig machen. Schlägt das Speichern fehl, bleiben die Bearbeitungen erhalten, und ein Dialog sagt, warum. Hat jemand anderes das Bundle inzwischen gespeichert, verwerfen Sie Ihre Bearbeitungen und öffnen den Explorer erneut.

:::tip

Solange es ungespeicherte Bearbeitungen gibt, ist der `Werkzeugkasten` deaktiviert. Um die Features eines Layers zu bearbeiten, verlassen Sie den Explorer.

:::

### <img src={require('/img/icons/explorer/leave.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Verlassen mit ungespeicherten Bearbeitungen {#verlassen-mit-ungespeicherten-bearbeitungen}

Wenn Sie den Explorer, die Kartenansicht oder das Projekt mit ungespeicherten Bearbeitungen verlassen, fragt GOAT zuerst: `Speichern und verlassen`, `Bearbeitungen verwerfen` oder `Weiter bearbeiten`.

## 4. Technische Details

**Eingefügte Haltestelle.** Auf jeder Fahrt erhält die Haltestelle eine Zeit nach ihrem Anteil am Linienweg zwischen ihren Nachbarn: auf halber Strecke, nach halber Zeit. Die Zeiten werden auf die Minute gerundet und reichen nie über die nächste Haltestelle hinaus. Ohne Zeit an einem der Nachbarn bleibt die neue Haltestelle ohne Zeit. Andere Zeiten ändern sich nicht. Eine Haltestelle bis 15 m neben dem Linienweg (50 m außer bei Bus-, O-Bus- und Straßenbahnlinien) wird auf ihn gelegt; sonst wird der Linienweg durch sie neu gezeichnet.

**Neue Linie.** Die Abfahrten folgen zwischen erster und letzter Abfahrt dem Takt jeder Verkehrszeit. Die Fahrzeit ergibt sich aus der Durchschnittsgeschwindigkeit des Netzes für das Verkehrsmittel (oder aller Verkehrsmittel, wenn es keine gibt), gerundet auf die Minute, mindestens 1 Minute; die Haltestellen werden nach Entfernung getaktet. Die Standardtakte sind 20 Minuten (Früh), 10 (HVZ vorm.), 15 (Mittag), 10 (HVZ nachm.), 20 (Abend) und 30 (Nacht), jeweils 2 bis 120 Minuten.

**Verlängerung.** Neue Haltestellen werden nach der eigenen Durchschnittsgeschwindigkeit der Linie in dieser Richtung getaktet, mindestens 1 Minute nach der bisherigen Endhaltestelle.

**Takt und Betriebszeit.** In jeder Verkehrszeit übernehmen die dann verkehrenden Fahrpläne die neuen Abfahrten. Jede neue Abfahrt behält die nächstgelegene vorhandene Fahrt innerhalb eines halben Takts, als Ganzes verschoben; übrige Fahrten werden gelöscht, Lücken erhalten Kopien der nächstgelegenen Fahrt. Eine frühere erste oder spätere letzte Abfahrt ergänzt Kopien der äußersten Fahrt im dortigen Takt der Linie; eine spätere erste oder frühere letzte Abfahrt löscht die Fahrten außerhalb der Betriebszeit.

**Geschwindigkeit.** Die Zeiten jeder Fahrt werden ab ihrer ersten Abfahrt skaliert: Bei +10 % dauert eine 30-Minuten-Fahrt 30 × 100 / 110 ≈ 27 Minuten. Der Bereich ist −50 % bis +100 %. Eine Warnung erscheint, wenn Fahrten im Schnitt schneller wären, als ihr Verkehrsmittel üblicherweise fährt (80 km/h bei Bussen, 70 bei Straßenbahnen, 100 bei U-Bahnen, 200 bei Zügen, 60 bei Fähren).

**Einrasten.** Linienwege von Bus-, O-Bus- und Straßenbahnlinien folgen der Autoroute zwischen den Haltestellen, berechnet von [OSRM](https://project-osrm.org/) auf OpenStreetMap-Daten über den öffentlichen Dienst der FOSSGIS ([routing.openstreetmap.de](https://routing.openstreetmap.de)), denselben Router wie die Auto-Messung auf der Karte. Als Autoroute nutzt sie keine reinen Busstraßen oder Busspuren. Wo sich kein plausibler Weg findet, wird der Abschnitt gerade gezeichnet, und eine Meldung weist darauf hin. Andere Verkehrsmittel werden gerade gezeichnet.

**Haltestelle verschieben.** Nur der Linienweg in der Nähe der Haltestelle wird neu gezeichnet, bis zu den Haltestellen davor und danach. Eine Verschiebung unter 1 m zählt nicht als Bearbeitung.

**Speichern.** Eine Speicherung schreibt alle Bearbeitungen oder keine. Sie wird abgelehnt, wenn jemand das Bundle gespeichert hat, nachdem Sie es geöffnet haben, und nach 50 Sekunden abgebrochen; in beiden Fällen wird nichts gespeichert.
