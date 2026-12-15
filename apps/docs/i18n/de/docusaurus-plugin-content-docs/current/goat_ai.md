---
description: "Fragen Sie GOAT AI, den KI-Assistenten, zu Ihren Projekten und Daten: Er findet Ihre Inhalte, fügt Daten aus dem Katalog, aus OpenStreetMap, Overture und dem ÖV-Netz von GOAT hinzu, liest Layer, Statistiken und angehängte PDFs und Bilder, gestaltet Layer und ändert die Karte, erstellt, ändert und startet Workflows und erklärt GOAT selbst anhand dieser Dokumentation. Antworten von GOAT AI verbrauchen KI-Credits."
sidebar_position: 2.5
---

# GOAT AI

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
  <Video src={require('/img/goat_ai/goat_ai_de.mp4').default} alt="GOAT AI beantwortet eine Planungsfrage in einem Projekt" />
</div>

GOAT AI ist der **in GOAT integrierte KI-Assistent**. Bitten Sie ihn in Ihren eigenen Worten, Projekte und Datensätze zu finden, zu erklären, was ein Layer enthält, Statistiken zu berechnen, Layer zu gestalten und die Karte zu ändern oder eine Analyse als Workflow zu erstellen und auszuführen. Er arbeitet mit Ihren eigenen GOAT-Berechtigungen und sieht und ändert daher nur, was auch Sie sehen und ändern dürften.

## 1. Erklärung

Der Assistent öffnet sich in einer Seitenleiste neben der Seite, auf der Sie arbeiten. Sie schreiben eine Nachricht, und der Assistent antwortet mit Text, mit Karten für das, was er gefunden hat, und, wo es passt, mit Änderungen, die er für Sie vornimmt, oder Vorschlägen, die Sie anwenden können. Für seine Antworten nutzt er GOATs eigene Werkzeuge: Er durchsucht Ihren Workspace und den Daten-Katalog, liest und gestaltet die Layer eines Projekts, ändert dessen Karte und erstellt Workflows aus den Werkzeugen der Toolbox. Alles, was er über Ihre Daten sagt, etwa Namen, Anzahlen und Werte, stammt aus diesen Werkzeugen. Allgemeine Fragen, zum Beispiel zu Planungsbegriffen oder Orten, beantwortet er aus seinem eigenen Wissen.

- **Er arbeitet mit Ihren Berechtigungen.** Jeder Schritt läuft mit Ihrer Anmeldung: Der Assistent findet nur, was Sie öffnen können, und ändert nur, was Sie bearbeiten dürfen. In einem Projekt, das Sie nur ansehen können, beantwortet er Fragen und kann Ihre Kartenansicht bewegen, erstellt und ändert aber nichts.
- **Er kennt die Seite, auf der Sie sind.** Jede Nachricht teilt dem Assistenten mit, von welcher Seite, aus welchem Projekt und welcher Ansicht sie kommt und was dort ausgewählt ist. In einem Projekt antwortet er zu dessen Layern, auf der Seite Katalog zum Katalog.
- **Ihre Organisation legt fest, wie er arbeitet.** Administratoren der Organisation schalten KI ein oder aus und wählen die Modellverbindung (siehe [KI-Einstellungen](./workspace/settings.md#ki)). Nutzt Ihre Organisation **GOAT AI (inklusive)**, verbrauchen Antworten [KI-Credits](#ai-credits).

:::info
Der Assistent ist in der Beta-Phase, und KI-Antworten können fehlerhaft sein. Prüfen Sie Ergebnisse, bevor Sie sie verwenden. Ist eine Antwort falsch oder fehlt etwas, sagen Sie es uns mit den Feedback-Schaltflächen darunter (siehe [Antworten](#answers)).
:::

## 2. Den Assistenten öffnen

Klicken Sie in der oberen Leiste auf <code>KI fragen</code>. Die Schaltfläche fehlt, wenn KI für Ihre Organisation ausgeschaltet oder auf Ihrer GOAT-Instanz nicht eingerichtet ist. Ein weiterer Klick auf die Schaltfläche schließt den Assistenten.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
  <img src={require('/img/goat_ai/dock_de.webp').default} alt="Der GOAT AI-Assistent neben einem Projekt geöffnet" style={{ maxWidth: "100%", objectFit: "cover"}}/>
  <p style={{ textAlign: 'center', fontSize: '0.9em' }}>Der KI-Assistent öffnet sich rechts neben dem Projekt. Eine leere Unterhaltung zeigt Vorschläge für die Seite, auf der Sie sind.</p>
</div>

## 3. Eine Frage stellen

Geben Sie Ihre Frage in <code>Stellen Sie eine Frage</code> ein und drücken Sie `Enter` oder klicken Sie auf <code>Senden</code>. `Umschalt+Enter` beginnt eine neue Zeile.

- **Kontext.** Unter dem Text zeigen kleine Chips, was die Nachricht dem Assistenten über die Seite mitteilt, zum Beispiel Projekt und Ansicht, <code>Ausgewählter Layer</code>, <code>Kartenansicht</code>, <code>Ausgewählter Workflow</code> oder auf der Seite Katalog die Suche und die Filter. Entfernen Sie einen Chip, wenn der Assistent ihn nicht nutzen soll.
- **Weitere Projekte als Quellen.** Klicken Sie auf <code>@ Quelle hinzufügen</code> oder geben Sie `@` ein, und wählen Sie ein anderes Projekt, das Sie öffnen können. Der Assistent darf dieses Projekt dann ebenfalls lesen, etwa um es mit dem geöffneten zu vergleichen. Eine Nachricht kann bis zu 10 Quellen nutzen.
- **Während eine Antwort läuft.** <code>Stopp</code> beendet die Antwort. Sie können Ihre nächste Nachricht auch schreiben, während der Assistent noch antwortet: Sie wartet als <code>In Warteschlange</code> über dem Eingabefeld und wird gesendet, sobald die Antwort endet. <code>Jetzt senden</code> stoppt die laufende Antwort und sendet sie sofort; <code>Entfernen</code> legt ihren Text zurück in das Eingabefeld.
- **PDFs und Bilder.** Klicken Sie auf <code>PDF oder Bild anhängen</code> (die Büroklammer), um PDFs und Bilder (PNG, JPEG, WebP, GIF) an die Unterhaltung anzuhängen, auch mehrere auf einmal. Sie können sie auch auf dem Assistenten ablegen oder ein Bild, etwa einen Screenshot, in das Nachrichtenfeld einfügen. Ein Bild erscheint als Bild in der Unterhaltung; klicken Sie darauf, um es größer zu sehen. Jede Datei erscheint als Chip mit ihrem Namen und, bei einem PDF, ihrer Seitenzahl, zum Beispiel <code>Plan.pdf · 12 Seiten</code>. Seiten mit gescanntem Text werden per Texterkennung (OCR) gelesen, sobald der Assistent sie öffnet. Eine Datei darf höchstens 50 MB groß sein, und eine Unterhaltung kann höchstens 10 Dateien enthalten (siehe [Angehängte Dateien lesen](#attached-files)).
- **Datendateien.** Legen Sie eine Datendatei auf dem Assistenten ab, öffnet GOAT den gewohnten Dialog zum Hochladen: Eine Datendatei wird als Datensatz hochgeladen, nicht an die Nachricht angehängt.

Der Assistent antwortet in der Sprache, in der Sie schreiben.

### Antworten {#answers}

Während der Assistent arbeitet, zeigt die Antwort die **Schritte**, die er ausführt, etwa eine Suche im Katalog oder eine Zählung von Features, jeweils in einer Zeile mit dem, was er gefunden hat. Dieselbe Änderung, mehrmals hintereinander ausgeführt, erscheint als eine Zeile, die sagt, wie oft, zum Beispiel <code>3-mal</code>. Danach folgen der Text der Antwort, **Karten** für das, worauf sie verweist, und, wenn er eine Änderung vorschlägt, eine **Vorschlagskarte** (siehe [Was GOAT AI kann](#capabilities)).

Unter der neuesten Antwort, und unter älteren, wenn Sie auf sie zeigen, finden Sie:

- <code>Rückgängig</code>, wenn die Antwort Stile von Layern, die Karte oder Workflows geändert hat (siehe [Layer gestalten und die Karte ändern](#style-and-map) und [Einen Workflow mit dem KI-Assistenten ändern](./workflows/workflow_interface.md#einen-workflow-mit-dem-ki-assistenten-ändern)). Sie können auch in Worten darum bitten, zum Beispiel <code>Mach die letzte Änderung rückgängig</code>: Der Assistent nimmt dann die Änderungen der letzten Antwort, die etwas geändert hat, auf dieselbe Weise zurück, wenn <code>Rückgängig</code> sie zurücknehmen kann. Kann es das nicht, zum Beispiel bei einem hinzugefügten Datensatz, sagt er das.
- <code>Antwort kopieren</code>, um die Antwort mit ihrer Formatierung zu kopieren: In Word oder Outlook eingefügt, behält sie Tabellen und Fettdruck; in einem Texteditor eingefügt, ist sie Markdown.
- <code>Details zur Antwort</code>: bei einer Antwort von GOAT AI die verbrauchten KI-Credits (wo die KI-Credits Ihrer Organisation gezählt werden), ihre <code>Schritte</code> und, wo bekannt, wo das Modell läuft, zum Beispiel <code>Läuft auf einem Modell, das in der EU gehostet wird.</code> Bei einer Antwort über die eigene Verbindung Ihrer Organisation das <code>Modell</code>, den <code>Anbieter</code> und die Anzahl der Tokens.
- <code>Gute Antwort</code> und <code>Schlechte Antwort</code>, um die Antwort zu bewerten. Nach <code>Schlechte Antwort</code> können Sie angeben, was besser sein könnte. Ein erneuter Klick auf die gewählte Schaltfläche entfernt Ihre Bewertung.

Hat der Assistent sich für eine Antwort die Karte angesehen (Schritt <code>Karte angeschaut</code>), erscheint das Bild, das er gesehen hat, unter der Antwort als <code>Die Karte, wie GOAT AI sie gesehen hat</code>. Das Bild wird nicht gespeichert: Es erscheint nur in dem Browser-Tab, in dem es aufgenommen wurde, bis Sie die Seite neu laden.

Schließen Sie den Assistenten oder öffnen Sie eine andere Unterhaltung, während eine Antwort läuft, läuft die Antwort weiter. Eine Meldung sagt Ihnen, wenn sie fertig ist.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
  <img src={require('/img/goat_ai/answer_de.webp').default} alt="Eine Antwort von GOAT AI mit Ergebniskarten" style={{ maxWidth: "400px", objectFit: "cover"}}/>
  <p style={{ textAlign: 'center', fontSize: '0.9em' }}>Die Antwort auf <i>Welche Layer enthält dieses Projekt?</i>: eine Karte pro Layer, mit <code>Zoomen</code>, und unter dem Text die Feedback-Schaltflächen.</p>
</div>

## 4. Was GOAT AI kann {#capabilities}

### Ihre Projekte, Datensätze, Workflows und Layouts finden

Fragen Sie nach Inhalten über Name, Thema, Ordner oder Eigentümer, zum Beispiel <code>Welche meiner Projekte nutzen Radverkehrsdaten?</code> Der Assistent durchsucht alles, was Sie öffnen können: Ihre eigenen Inhalte und das, was mit Ihnen, Ihren Teams und Ihrer Organisation geteilt ist, freigegebene Ordner eingeschlossen. Er findet auch die Workflows und Layouts in Projekten, die Layer, die Projekte enthalten, und passende Vorlagen.

Was er empfiehlt, erscheint als Karten mit einer kurzen Notiz, warum es wichtig ist. Jede Karte hat höchstens eine Schaltfläche, die GOAT nach der Art des Elements und der Seite wählt, auf der Sie sind:

- <code>Öffnen</code> öffnet ein Projekt oder einen Workflow oder ein Layout in seinem Projekt. Sind Sie in einem Projekt, öffnet sich ein anderes Projekt in einem neuen Tab, sodass das geöffnete offen bleibt.
- <code>Zoomen</code> wählt einen Layer des geöffneten Projekts aus und zoomt die Karte auf ihn, in der Ansicht `Karte`.
- <code>Hinzufügen</code> fügt einen Datensatz dem geöffneten Projekt hinzu, wenn Sie es bearbeiten dürfen. Eine Meldung bestätigt das, mit <code>Rückgängig</code>, um ihn wieder zu entfernen. Außerhalb eines solchen Projekts fragt <code>Hinzufügen…</code> zuerst, zu welchem Projekt er hinzugefügt werden soll.
- Das Augen-Symbol zeigt eine <code>Vorschau</code> eines Datensatzes; <code>Alle Details</code> öffnet seine vollständigen Informationen.

### Daten zu einem Projekt hinzufügen {#add-data}

Fragen Sie nach den Daten, die Ihre Frage oder Karte braucht, zum Beispiel <code>Welche Datensätze gibt es zur Bevölkerung?</code> oder <code>Lade alle Spielplätze in Mannheim aus OpenStreetMap</code>. Der Assistent fügt Daten aus diesen Quellen hinzu:

- **Datensätze Ihrer Organisation.** Fragen Sie nach Daten zu einem Thema oder Ort, sucht der Assistent gleichzeitig in den Datensätzen Ihrer Organisation und im Katalog und zeigt die Datensätze Ihrer Organisation zuerst.
- **Der [GOAT-Daten-Katalog](./workspace/catalog.md).** Der Assistent grenzt einen Ort auf seine Region ein und liest den vollständigen Eintrag eines Datensatzes: Beschreibung, Lizenz, Herausgeber, Jahre, Ausdehnung und bei einem Datenpaket dessen Layer und Felder. Sie können auch nach den Einträgen fragen, zum Beispiel <code>Welche dieser Datensätze dürfen kommerziell genutzt werden?</code> Seine Datensätze erscheinen als Karten mit der Markierung <code>Aus dem GOAT-Katalog</code>, mit <code>Hinzufügen</code> und einer Vorschau. Möchten Sie die Ergebnisse auf der Seite Katalog selbst sehen, bitten Sie darum: Der Assistent schlägt Suche und Filter in einer Karte vor (siehe [Vorschläge anwenden](#suggestions)).
- **OpenStreetMap und Overture Maps.** Features einer Art, etwa Spielplätze, Supermärkte oder Radwege, für einen Ort oder den aktuellen Kartenausschnitt, als neuer Layer des Projekts. Seine Schritte zeigen das als <code>Daten aus OpenStreetMap oder Overture geladen</code>, und die Antwort nennt die Quelle und ihre Lizenz. OpenStreetMap wird von Freiwilligen erfasst und kann daher stellenweise unvollständig sein. Dieselben Daten können Sie auch selbst mit [Layer hinzufügen](./map/layers.md#layer-hinzufügen) laden.
- **Das ÖV-Netz von GOAT.** Das Netz, zugeschnitten auf einen Ort oder den aktuellen Kartenausschnitt, als ÖV-Datenpaket (GTFS) im Projekt, auch im Ordner des Projekts gespeichert. Routing-Werkzeuge nutzen es dort, etwa für Einzugsgebiete und Heatmaps mit dem ÖV. Seine Schritte zeigen das als <code>ÖV-Netz zugeschnitten</code>.
- **Features, die er selbst nennt.** Zum Beispiel Standorte aus einem angehängten PDF oder Zeilen aus einer Tabelle, als neuer Layer des Projekts (siehe [Angehängte Dateien lesen und Adressen suchen](#attached-files)). Seine Schritte zeigen das als <code>Layer im Projekt angelegt</code>. Die Beschreibung des Layers sagt, dass GOAT AI ihn angelegt hat und aus welcher Quelle.

Der Assistent fügt Daten nur einem Projekt hinzu, das Sie bearbeiten dürfen. Einen Datensatz fügt er hinzu, und aus OpenStreetMap, Overture oder dem ÖV-Netz lädt er, erst nachdem Sie das in einer Karte ausgewählt haben (siehe [Sie fragen, wenn es eine Wahl gibt](#ask-you)); bei einem Ladevorgang sagt die Karte, was er laden würde, wo und ungefähr wie viel. Einen Layer aus Features, die er nennt, legt er an, wenn Sie darum bitten. Ein großer Ladevorgang läuft im Hintergrund weiter: Der Schritt sagt das, und der Layer erscheint, sobald er fertig ist.

### Erklären, wie GOAT funktioniert {#how-to}

Fragen Sie, wie etwas in GOAT geht, wo Sie es finden oder ob GOAT es kann, zum Beispiel <code>Wo ändere ich die Farben eines Layers?</code> Der Assistent liest die passende Seite dieser Dokumentation in der Sprache Ihrer Oberfläche und antwortet mit den Namen der Schaltflächen und Menüs, wie GOAT sie anzeigt. Wenn die Dokumentation eine Frage nicht abdeckt, sagt er das, statt zu raten.

### Fragen zu den Daten eines Projekts beantworten

In einem Projekt liest der Assistent die Layer des Projekts und beantwortet Fragen dazu, zum Beispiel <code>Welche Felder hat „Schulen“?</code> oder <code>Wie viele Bushaltestellen liegen im Stadtbezirk Pasing?</code> Er kann:

- die Layer und Gruppen des Projekts auflisten, mit ihren Typen, Filtern, Ausdehnungen und dem ausgewählten Layer;
- die Felder eines Layers und ihre Typen auflisten;
- Features zählen, alle oder nur die, die zu einem Filter passen;
- ein Feld beschreiben: Minimum, Maximum, Mittelwert, Standardabweichung und Klassengrenzen bei Zahlen, die häufigsten Werte bei Text;
- Flächen von Polygonen berechnen, auch je Gruppe;
- eine Statistik je Gruppe berechnen, etwa Summe, Mittelwert oder Anzahl der Features je Stadtbezirk, und Anteile an einem anderen Layer, zum Beispiel die erreichbaren Einwohner als Anteil aller Einwohner je Stadtbezirk;
- einige Features eines Layers ansehen, um zu sehen, wie die Daten aussehen;
- die Workflows und Layouts des Projekts auflisten und erklären, was sie tun.

Die Zahlen stammen aus GOAT, nicht vom Modell: Statistiken, Anteile und Summen berechnet GOAT, bevor der Assistent darüber schreibt. Die Daten eines gesperrten Layers kann der Assistent nicht lesen.

Außerhalb eines Projekts können Sie nach jedem Projekt fragen, das Sie öffnen können, oder es mit <code>@ Quelle hinzufügen</code> als Quelle hinzufügen.

### Angehängte Dateien lesen und Adressen suchen {#attached-files}

Hängen Sie ein PDF oder ein Bild an Ihre Nachricht an und fragen Sie dazu, zum Beispiel <code>Fasse die Festsetzungen dieses Bebauungsplans zusammen</code> oder <code>Zeige die fünf Standorte aus dem PDF als Punkte auf der Karte</code>. Der Assistent:

- **liest angehängte Dateien**: die Gliederung eines PDFs, die Seiten, die bestimmte Wörter enthalten, oder Seiten nach ihrer Nummer. Gescannte Seiten und Bilder liest er, sobald er sie öffnet. Seine Schritte zeigen das als <code>Angehängtes PDF gelesen</code>;
- **sucht eine Adresse oder einen Ort** und kann die Karte dorthin bewegen. Seine Schritte zeigen das als <code>Adresse gesucht</code>;
- **bringt, was er gefunden hat, auf die Karte** als neuen Layer, zum Beispiel Standorte aus einem PDF (siehe [Daten zu einem Projekt hinzufügen](#add-data)).

Features nach Adresse platziert der Assistent nur, wo Ihre Organisation einen eigenen Geocoder (Pelias) eingerichtet hat. Mit der Ortssuche von Mapbox allein kann er Ihnen zeigen, wo eine Adresse liegt, legt aber keine Features aus Adressen an. Eine Adresse, die er nicht findet, lässt er weg, und die Antwort nennt sie.

Eine angehängte Datei gehört zu ihrer Unterhaltung: Sie wird nicht in Ihren Inhalten gespeichert. Sie wird mit der Unterhaltung gelöscht, oder nach 30 Tagen, in denen sie nicht gelesen wurde.

### Layer gestalten und die Karte ändern {#style-and-map}

In der Ansicht `Karte` eines Projekts, das Sie bearbeiten dürfen, ändert der Assistent, wie Layer aussehen und was die Karte zeigt. Bitten Sie zum Beispiel: <code>Färbe die Stadtbezirke nach Bevölkerungsdichte</code>, <code>Beschrifte die Haltestellen ab Zoomstufe 13 mit ihrem Namen</code> oder <code>Zeige nur die Schulen in Pasing</code>. Er kann:

- **Layer nach ihren Daten gestalten**: Farben nach einem Feld, in Klassen oder als stufenloser Verlauf, die häufigsten Kategorien und den Rest in Grau, Größen nach einer Zahl, Höhen für die 3D-Ansicht, Punkte als Heatmap, Cluster oder Sechsecke und die Farben von Raster-Layern. Er liest die Werte eines Felds, bevor er danach gestaltet, wählt Klassen und Paletten, die zu den Daten passen, und Farben, die sich von der aktuellen Grundkarte abheben, ob hell, dunkel oder Satellitenbild;
- **Beschriftungen und Symbole hinzufügen**: Beschriftungen aus einem Feld, ab einer Zoomstufe Ihrer Wahl, und Symbole aus der Bibliothek von GOAT oder Emoji;
- **Popups, Legendentexte und Zoombereiche festlegen**: welche Felder ein Popup zeigt, die Titel und Klassennamen der Legende und ab welcher Zoomstufe ein Layer oder eine Beschriftung erscheint;
- **Layer nach Bedingungen filtern**, zum Beispiel <code>Einwohner größer als 5.000</code>, **und nach einem Gebiet**: innerhalb oder außerhalb von Regionen, die er über ihren Namen findet, von Features eines anderen Polygon-Layers des Projekts (zum Beispiel einiger Stadtbezirke) oder des aktuellen Kartenausschnitts. Er schreibt den Filter so, wie ihn der Tab <code>Filtern</code> des Layers schreibt, sodass Sie ihn dort sehen und ändern können (siehe [Filter](./map/filter.md)). Ein sehr detaillierter Umriss, etwa der einer großen Region, wird vereinfacht, damit er in die Größengrenze des Filters passt, und die Antwort sagt das;
- **Layer ausblenden, einblenden, umbenennen, anordnen und gruppieren** und einen Layer auf einen anderen seiner [benannten Stile](./map/layer_style/style.md#named-styles) umschalten;
- **Grundkarte, Ansicht und 3D-Szene ändern**: eine andere Grundkarte, Gelände, 3D-Gebäude, Himmel und Nebel, ein Sprung zu einem Ort oder zu einem Layer sowie 2D oder 3D.

**Änderungen werden direkt angewendet.** Dafür fragt der Assistent nicht nach; seine Schritte sagen, was sich geändert hat, zum Beispiel <code>Stil geändert</code> oder <code>Karte geändert</code>. <code>Rückgängig</code> am Ende der Zeile, die die Änderung nennt, nimmt die Änderungen der Antwort an Stilen und an der Karte zurück; die Zeile zeigt danach <code>Rückgängig gemacht</code>. Hat seitdem jemand denselben Stil oder die Karte geändert, fragt <code>Rückgängig</code> zuerst, und <code>Trotzdem rückgängig machen</code> nimmt auch diese späteren Änderungen zurück. Eine Änderung der Ansicht gehört Ihnen allein und wird nicht für das Projekt gespeichert, daher lässt <code>Rückgängig</code> sie unverändert: <code>Zur vorherigen Ansicht</code> unter den Schritten der Antwort bewegt die Karte zurück.

**Er bearbeitet den aktuellen Stil.** Der Assistent ändert den Stil, den der Layer zeigt, auch bei einer großen Änderung wie einem ganz neuen Aussehen, und <code>Rückgängig</code> ist der Weg zurück. Einen neuen benannten Stil erstellt er nur, wenn Sie darum bitten, zum Beispiel <code>als neuen Stil</code> oder <code>behalte den aktuellen</code>, und zwei oder drei Varianten zur Auswahl, wenn Sie nach Optionen fragen, zum Beispiel <code>gib mir zwei Optionen</code>. Bei Varianten fragt er Sie danach, welcher Stil auf der Karte erscheinen soll; die anderen bleiben unter den benannten Stilen des Layers. Ein Layer hat höchstens 10 benannte Stile; hat er 10, fragt der Assistent, welcher ersetzt werden soll. Eine offene Bitte wie <code>Lass es besser aussehen</code> führt zu einer Änderung und einer kurzen Antwort.

**Er gestaltet die Karte ruhig.** Bei einer Karte mit mehreren Layern wählt der Assistent den Layer, nach dem Sie fragen, als Schwerpunkt und gibt ihm eine Farbfamilie, zeichnet die anderen Layer als Umriss oder in Grau oder blendet sie aus und blendet Layer aus, die das Ergebnis nicht braucht. Einen Layer ein- oder auszublenden macht er selbst und überlässt es nie Ihnen. Er rundet Klassengrenzen, schreibt eine Einheit und einen Titel, der sagt, was gezählt wird, und prüft das Ergebnis danach, etwa mit einem Blick auf ein Bild der Karte: ob die unterste Klasse auf der Grundkarte zu sehen ist und ob kein Layer das Ergebnis verdeckt. Bitten Sie um eine Skala von Grün nach Rot, setzt er das um, weist einmal darauf hin, dass Menschen mit Farbsehschwäche diese Farben nicht unterscheiden können, und bietet ein sicheres Paar wie Orange zu Blau an.

**Das Entfernen eines Layers fragt zuerst.** Soll ein Layer nur nicht mehr zu sehen sein, bitten Sie den Assistenten, ihn auszublenden. Bitten Sie ihn, einen Layer zu entfernen, fragt er Sie zuerst und sagt, was mit dem Layer wegfällt, etwa seine Stile und sein Filter, und wo der Layer noch genutzt wird, zum Beispiel im Dashboard, in einem Workflow oder in einem Drucklayout. Erst wenn Sie das Entfernen wählen, entfernt er den Layer. Ein entfernter Layer kommt mit <code>Rückgängig</code> nicht zurück.

**Was er nicht kann.** Er kann eine Filterbedingung oder ein Gebiet nicht ein- oder ausschalten und keine Form für ein Gebiet zeichnen: Nutzen Sie dafür den Tab <code>Filtern</code> des Layers. Ergänzt er ein Gebiet, das Sie ausgeschaltet haben, bleibt es ausgeschaltet; ein Gebiet, das er an die Stelle Ihres Gebiets setzt, ist eingeschaltet. Er ändert nicht den Standardstil eines Datensatzes, denn ein Stil, den er ändert, gehört zum Layer in diesem Projekt. Er kann keinen Stil löschen, keine Daten hochladen und keine Features oder ihre Werte bearbeiten.

### Vorschläge anwenden {#suggestions}

Manche Antworten schlagen in einer **Vorschlagskarte** eine Änderung an der Seite vor. Nichts ändert sich, bis Sie den Vorschlag anwenden. In einer solchen Karte schlägt der Assistent eine Suche und Filter für den Katalog vor: Auf der Seite Katalog setzt <code>Auf Seite anwenden</code> sie; an anderer Stelle öffnet <code>Im Katalog öffnen</code> den Katalog damit.

Nachdem Sie einen Vorschlag angewendet haben, nimmt <code>Rückgängig</code> auf der Karte ihn zurück. <code>Verwerfen</code> blendet ihn aus. Eine Kartenansicht, die in einer früheren Unterhaltung vorgeschlagen wurde, lässt sich in der Ansicht `Karte` des Projekts weiterhin mit <code>Auf Karte anwenden</code> anwenden.

### Workflows erstellen, ändern und ausführen

In den Ansichten `Karte` und `Workflows` eines Projekts, das Sie bearbeiten dürfen, erstellt der Assistent Analysen als [Workflows](./category/workflows):

- **Erstellen**: Beschreiben Sie die Analyse, und der Assistent nutzt eine passende Workflow-Vorlage oder erstellt den Workflow aus den Werkzeugen Ihrer Toolbox, prüft ihn wie der Editor und legt ihn im Projekt an.
- **Ändern**: Bitten Sie ihn, einen Workflow zu ändern, etwa eine Einstellung, einen Schritt oder eine Notiz. Er ändert nur, worum Sie gebeten haben, und jede Antwort, die etwas geändert hat, lässt sich rückgängig machen.
- **Ausführen**: Fragen Sie nach einem Ergebnis, und der Assistent führt den Workflow aus, wartet auf ihn und berichtet das Ergebnis mit den Layern, die der Lauf gespeichert hat. Einen Workflow, den er nicht in dieser Unterhaltung erstellt hat, führt er erst aus, wenn Sie zustimmen. Die Ergebnisse eines Workflows, den er erstellt hat, ersetzen die seines vorherigen Laufs, sodass ein erneuter Lauf nach einer Änderung nicht jedes Ergebnis doppelt anlegt.

Die Workflow-Seiten beschreiben all das im Detail: [Einen Workflow mit dem KI-Assistenten erstellen](./workflows/workflow_interface.md#einen-workflow-mit-dem-ki-assistenten-erstellen), [Einen Workflow mit dem KI-Assistenten ändern](./workflows/workflow_interface.md#einen-workflow-mit-dem-ki-assistenten-ändern) und [Einen Workflow mit dem KI-Assistenten ausführen](./workflows/workflow_interface.md#einen-workflow-mit-dem-ki-assistenten-ausführen).

### Sie fragen, wenn es eine Wahl gibt {#ask-you}

Wenn nur Sie entscheiden können, etwa welcher von mehreren Datensätzen genutzt werden soll oder ob ein Layer entfernt werden soll, fragt der Assistent Sie in einer Karte mit bis zu vier Fragen mit jeweils einigen Optionen. Die Option, die er vorschlägt, ist mit <code>Empfohlen</code> markiert. Wählen Sie eine Option oder <code>Eigene Antwort eingeben</code> und dann <code>Antwort senden</code>; bei mehreren Fragen führen <code>Weiter</code> und <code>Überprüfen</code> Sie durch die Fragen. Um stattdessen im Eingabefeld zu antworten, klicken Sie auf <code>Stattdessen als Text antworten</code>.

Der Assistent fügt Ihrem Projekt einen Datensatz nur hinzu, wenn Sie ihn in einer solchen Karte wählen, nie, weil er irgendwo davon gelesen hat. Er fragt nicht nach, wenn er die gewünschte Änderung einfach vornehmen kann.

## 5. Unterhaltungen {#conversations}

Jede Unterhaltung wird gespeichert, und nur Sie sehen Ihre Unterhaltungen. Klicken Sie auf den Titel in der Kopfzeile des Assistenten (im Vollbild stehen sie neben der Unterhaltung), um sie zu sehen, gruppiert nach <code>Heute</code> und <code>Früher</code>:

- <code>Unterhaltungen durchsuchen</code> findet eine Unterhaltung über ihren Titel oder ihre erste Nachricht.
- In einem Projekt zeigt <code>Dieses Projekt</code> die Unterhaltungen dieses Projekts und <code>Alle</code> alle Unterhaltungen.
- Über das Menü hinter den drei Punkten einer Unterhaltung können Sie sie <code>Umbenennen</code> oder <code>Löschen</code>. Löschen entfernt auch ihre Antworten und kann nicht rückgängig gemacht werden.

Eine Unterhaltung, die in einem Projekt begonnen wurde, gehört zu diesem Projekt und kann nur dort fortgesetzt werden. An anderer Stelle geöffnet, weist sie darauf hin, mit <code>Im Projekt öffnen</code>, um dorthin zu wechseln, oder <code>Neue Unterhaltung hier</code>, um eine neue zu beginnen.

## 6. Berechtigungen und Daten

- **Ihre Berechtigungen.** Der Assistent nutzt für jeden Schritt Ihre Anmeldung. Er findet nur Inhalte, die Sie öffnen können, liest nie einen gesperrten Layer und ändert Stile, die Karte und Workflows, erstellt Workflows und fügt Datensätze nur in einem Projekt hinzu, das Sie bearbeiten dürfen. Er löscht nie ein Projekt, einen Datensatz oder einen Workflow. Einen Layer entfernt er nur, nachdem Sie es bestätigt haben.
- **Was das Modell erreicht.** Ihre Nachrichten und die Daten, die der Assistent für die Antwort liest, werden an das KI-Modell übermittelt, das Ihre Organisation nutzt: alles, was Sie in GOAT sehen können, einschließlich Beispielzeilen und Abfrageergebnissen, und der Inhalt der Dateien, die Sie anhängen. Eine Organisation, deren Daten nicht an das Modell von GOAT AI gehen sollen, schaltet KI aus oder nutzt eine eigene Verbindung ohne Ausweichen auf GOAT AI, in den [KI-Einstellungen](./workspace/settings.md#ki).
- **Welches Modell.** <code>GOAT AI (inklusive)</code> ist GOATs eigene Modellverbindung. Eine Organisation kann stattdessen eine eigene Verbindung mit eigenem Anbieter und Schlüssel nutzen; Anfragen daran unterliegen der Vereinbarung der Organisation mit diesem Anbieter. Fällt dieser Anbieter aus und lässt die Organisation es zu, kann eine Antwort auf GOAT AI ausweichen, und die Antwort weist dann darauf hin.

## 7. KI-Credits {#ai-credits}

Antworten von GOAT AI werden aus dem Kontingent an **KI-Credits** Ihrer Organisation bezahlt. KI-Credits sind getrennt von den Credits, die Werkzeug- und Workflow-Läufe, Downloads und Exporte verbrauchen.

**Was eine Antwort kostet.** Eine Antwort kostet KI-Credits nach der Zahl ihrer **Schritte**, also der Werkzeugaufrufe, die der Assistent dafür gemacht hat, nie nach dem Modell dahinter. Mit den Standardkonditionen von GOAT:

| Schritte der Antwort | KI-Credits |
|---|---|
| bis 10 | 1 |
| 11 bis 20 | 2 |
| mehr als 20 | 3 |

Das Fenster zu den KI-Credits im Assistenten (siehe unten) zeigt die Regel, die für Ihre Organisation gilt.

**Was gezählt wird.** Eine Antwort wird gezählt, wenn sie vollständig ist, wenn sie die Grenze des Assistenten für eine Antwort erreicht und wenn ihre Zeit abläuft oder Sie sie stoppen, nachdem sie mindestens einen Schritt ausgeführt hat. Sie ist kostenlos, wenn der Anbieter des Modells oder GOAT ausfällt, wenn die Antwort unterbrochen wird und wenn sie vor ihrem ersten Schritt endet. Jede Antwort wird einmal gezählt.

**Wie viele KI-Credits es gibt.** Mit den Standardkonditionen von GOAT erhält ein Abonnement jeden Monat 200 KI-Credits je Bearbeiter-Platz und ein Testzeitraum 100 KI-Credits für den ganzen Testzeitraum. Das Kontingent eines Abonnements wird jeden Monat zusammen mit den Credits neu aufgefüllt; das eines Testzeitraums gilt bis zu dessen Ende.

**Wo Sie sie sehen.** Neben <code>Senden</code> zeigt ein kleiner Ring, wie viel des Kontingents genutzt ist. Er wird orange und zeigt, wie viele übrig sind, wenn weniger als ein Zehntel übrig ist, und rot, wenn sie aufgebraucht sind. Ein Klick darauf zeigt <code>KI-Credits · Ihre Organisation</code>: den in diesem Monat (oder in Ihrem Testzeitraum) genutzten Anteil, das Datum, an dem das Kontingent neu aufgefüllt wird, wie viele KI-Credits übrig sind und wie eine Antwort gezählt wird. Eigentümer und Administratoren finden dort <code>Nutzung ansehen →</code>, das die Seite [Nutzung](./workspace/settings.md#nutzung) mit den KI-Credits jedes Mitglieds öffnet.

**Wenn sie aufgebraucht sind**, ersetzt eine Zeile wie <code>Die KI-Credits dieses Monats sind aufgebraucht. Neu ab …</code> das Eingabefeld. Die Unterhaltungen bleiben lesbar. Ein Administrator Ihrer Organisation kann weitere KI-Credits anfragen.

:::info
KI-Credits zählen nur, wo GOAT AI antwortet und GOAT mit Abrechnung läuft. Antworten über die eigene Verbindung Ihrer Organisation verbrauchen nie KI-Credits, und ein selbst gehostetes GOAT hat kein Limit (siehe [KI-Assistent](./self_hosting/docker_compose/configuration.md#assistant) in der Dokumentation zum Selbst-Hosting).
:::

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
  <img src={require('/img/goat_ai/credits_de.webp').default} alt="Das KI-Credits-Fenster im Assistenten" style={{ maxWidth: "380px", objectFit: "cover"}}/>
  <p style={{ textAlign: 'center', fontSize: '0.9em' }}>Das KI-Credits-Fenster, geöffnet über den Ring neben <code>Senden</code>: der Anteil, der diesen Monat genutzt ist, die verbleibenden KI-Credits und wie eine Antwort gezählt wird.</p>
</div>

## 8. GOAT aus Ihren eigenen KI-Werkzeugen nutzen

Externe KI-Agenten können sich über den **MCP-Endpunkt** (Model Context Protocol) mit GOAT verbinden, den der Assistent bereitstellt. Sie handeln mit den Berechtigungen der Person, die sie verbindet. Derzeit bietet der Endpunkt die Katalog-Werkzeuge: den Daten-Katalog durchsuchen, seine Filter auflisten, Regionen nachschlagen und den Eintrag eines Datensatzes lesen. Adresse und Einstellungen des Endpunkts finden Sie in der Dokumentation zum Selbst-Hosting unter [KI-Assistent](./self_hosting/docker_compose/configuration.md#assistant).
