---
description: "Öffnen Sie das Stil-Panel eines Layers, legen Sie mehrere benannte Stile je Layer an, stellen Sie Füllung, Umriss, Linie, Symbol, Beschriftung und Höhe von Punkten, Linien und Polygonen ein, gestalten Sie jede davon nach einem Datenfeld, nach Klassen oder nach Zoom, zeigen Sie Punkte als Heatmap, Cluster oder H3-Sechsecke."
sidebar_position: 1
toc_max_heading_level: 4
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# Stil

**Das Stil-Panel legt fest, wie ein Layer auf der Karte aussieht.** GOAT gibt jedem neuen Layer einen ruhigen Stil, der zu seinen Daten passt: eine gedeckte Farbe, Flächen mit heller Füllung und dünner Umrandung, Punkte mit 6 px und kleine Kreise bei mehr als 1.000 Punkten. Im Panel ändern Sie Farben, Breiten, Symbole und Beschriftungen, gestalten sie nach Ihren Daten, legen mehrere Stile je Layer an und wechseln zwischen ihnen. Jede Änderung erscheint sofort auf der Karte und wird automatisch gespeichert. Rasterdateien und Kartendienste beschreibt [Raster-Layer](./raster.md).

## Das Stil-Panel öffnen {#open-the-style-panel}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie im <code>Layer</code>-Panel auf Ihren Layer. Rechts öffnet sich das Einstellungs-Panel des Layers mit den Tabs <code>Stil</code>, <code>Filtern</code> und <code>Metadaten</code>; der Tab <code>Stil</code> ist ausgewählt. Ein Raster-Layer hat die Tabs <code>Stil</code> und <code>Metadaten</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie in einem der Abschnitte auf eine Zeile, um ihren Editor neben dem Panel zu öffnen, und ändern Sie dort die Werte. Die Karte folgt jeder Änderung.</div>
</div>

Unter dem Kopf zeigt die Stilzeile den Namen des aktiven Stils (siehe [Benannte Stile](#named-styles)), ob Ihre Änderungen gespeichert sind, und die Schaltflächen <code>Rückgängig (Strg+Z)</code> und <code>Wiederholen (Strg+Umschalt+Z)</code>.

:::info Speichern
Es gibt keine Speichern-Schaltfläche. Ein Häkchen in der Stilzeile bedeutet <code>Gespeichert</code>; solange eine Änderung unterwegs ist, steht dort <code>Wird gespeichert…</code>. Ohne Verbindung meldet das Panel <code>Offline, Änderungen bleiben erhalten, solange diese Seite offen ist</code> und speichert, sobald die Verbindung zurück ist.
:::

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/style_tab_de.webp').default} alt="Der Tab Stil eines Polygon-Layers mit dem Symbol-Abschnitt, Regeln, Layer, Legende und Popup" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Abschnitte je Layer-Typ {#how-the-panel-works}

Welche Abschnitte das Panel zeigt, hängt vom Layer ab:

| Layer | Abschnitte, von oben nach unten |
| ----- | ------------------------------- |
| **Punkte** | <code>Allgemein</code> ([wie Punkte gezeichnet werden](#how-points-are-drawn)), [<code>Punkte</code>](#points), [<code>Regeln</code>](./rules.md), [<code>Layer</code>](./layer_settings.md), [<code>Legende</code>](./legend.md), [<code>Popup</code>](./popup.md) |
| **Linien** | [<code>Linien</code>](#lines), [<code>Regeln</code>](./rules.md), [<code>Layer</code>](./layer_settings.md), [<code>Legende</code>](./legend.md), [<code>Popup</code>](./popup.md) |
| **Polygone** | [<code>Polygone</code>](#polygons), [<code>Regeln</code>](./rules.md), [<code>Layer</code>](./layer_settings.md), [<code>Legende</code>](./legend.md), [<code>Popup</code>](./popup.md) |
| **Rasterdatei, Kartendienst** | Siehe [Raster-Layer](./raster.md) |

Der nach der Geometrie benannte Abschnitt (<code>Punkte</code>, <code>Linien</code> oder <code>Polygone</code>) enthält das Symbol: eine Zeile je Teil, etwa <code>Füllung</code>, <code>Umriss</code> oder <code>Beschriftung</code>. Diese Seite beschreibt das Symbol und die Darstellung von Punkten; <code>Regeln</code>, <code>Layer</code>, <code>Legende</code> und <code>Popup</code> haben eigene Seiten.

## Benannte Stile {#named-styles}

Ein Layer kann bis zu 10 benannte Stile haben, zum Beispiel einen nach Bevölkerung und einen nach Baualter. Der aktive Stil wird auf der Karte gezeichnet und im Panel bearbeitet.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie in der Stilzeile auf den Namen des aktiven Stils. Neben dem Panel öffnen sich die Stile des Layers.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie auf einen Stil, um ihn zu aktivieren, oder auf <code>Neuer Stil</code>, um einen hinzuzufügen. Das Menü eines Stils (die drei Punkte) bietet <code>Umbenennen</code>, <code>Duplizieren</code>, <code>Nach oben</code>, <code>Nach unten</code>, <code>Als Standard des Datensatzes festlegen</code>, <code>Auf den Stil des Datensatzes zurücksetzen</code> und <code>Löschen</code>. Beim letzten Stil ist <code>Löschen</code> ausgegraut.</div>
</div>

:::warning
<code>Löschen</code> entfernt einen Stil sofort, ohne Rückfrage, und <code>Rückgängig</code> kann ihn nicht zurückholen.
:::

- **Der Standardstil des Datensatzes.** Der erste Stil eines Layers in einem Projekt ist eine Kopie des Standardstils des Datensatzes. <code>Als Standard des Datensatzes festlegen</code> macht einen Stil zum Standard des Datensatzes, sodass andere Projekte, die den Datensatz hinzufügen, mit ihm beginnen. Dafür brauchen Sie das Recht, den Datensatz zu bearbeiten; bei Katalog-Layern wird die Option nicht angeboten.
- **Einen Stil auf einen anderen Layer übertragen.** Klicken Sie unten in der Liste der Stile auf <code>Stil kopieren</code> und dann bei einem anderen Layer derselben Geometrie auf <code>Stil einfügen</code>. Der eingefügte Stil ersetzt den aktiven Stil dieses Layers.
- **Veröffentlichte Karten.** Betrachter eines veröffentlichten Projekts können zwischen den Stilen eines Layers wechseln; ihre Wahl wird nicht gespeichert.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/named_styles_de.webp').default} alt="Das geöffnete Menü der benannten Stile oben im Panel, mit einigen Stilen und den Aktionen Duplizieren, Umbenennen und Löschen" style={{ maxHeight: "auto", maxWidth: "680px", objectFit: "cover"}}/>
</div>

## So funktionieren die Editoren {#how-the-editors-work}

- **Zeilen und Editoren.** Eine Zeile fasst ihren Teil zusammen, etwa mit einem Farbfeld und einer Breite. Ein Klick darauf öffnet den Editor des Teils neben dem Panel; mit `Esc` schließen Sie ihn.
- **Teile ein- und ausschalten.** Optionale Teile, etwa <code>Umriss</code>, <code>Pfeile</code> oder <code>Beschriftung</code>, haben einen Schalter im Kopf ihres Editors. Schalten Sie einen Teil wieder ein, kommen seine letzten Einstellungen zurück.
- **Wie ein Wert festgelegt wird.** Die kleine Schaltfläche rechts neben einer Eigenschaft setzt sie auf einen Wert für alle Objekte oder gestaltet sie nach Ihren Daten oder nach dem Zoom. Siehe [Nach Daten gestalten](#style-by-data).
- **Auto-Farben.** Wo eine Farbe dem Layer folgen kann, etwa bei einem Umriss, einer Randlinie oder einer Beschriftung, bietet die Farbauswahl <code>Auto</code>: GOAT leitet die Farbe aus der Füllung ab und passt sie an, wenn sich die Füllung ändert.
- **Zurück zum Stil des Datensatzes.** <code>Auf den Stil des Datensatzes zurücksetzen</code> (der kreisförmige Pfeil im Kopf eines Editors) setzt diesen Teil so zurück, wie ihn der Standardstil des Datensatzes hat.
- **Zoombereich eines Teils.** Jeder Editor endet mit <code>Sichtbar</code>, den Zoomstufen, bei denen der Teil gezeichnet wird. Siehe [Layer-Einstellungen](./layer_settings.md#visible).

## Polygone {#polygons}

| Zeile | Was sie bewirkt |
| ----- | --------------- |
| <code>Füllung</code> | Farbe, Deckkraft und ein optionales Muster über der Farbe, etwa eine Schraffur oder Punkte. |
| <code>Umriss</code> | Der Rand. <code>Innen</code> verhindert, dass sich die Umrisse benachbarter Polygone überdecken. |
| <code>Höhe</code> | Hebt die Polygone in 3D an, siehe [Höhe](#height). |
| <code>Marker</code> | Ein Symbol oder Kreis im Inneren jedes Polygons, siehe [Marker auf Polygonen und Linien](#markers-on-polygons-and-lines). |
| <code>Beschriftung</code> | Text auf jedem Polygon, siehe [Beschriftungen](#labels). |

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/fill_editor_de.webp').default} alt="Die Editoren Füllung und Umriss eines Polygon-Layers neben der Karte" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Linien {#lines}

| Zeile | Was sie bewirkt |
| ----- | --------------- |
| <code>Linie</code> | Farbe, Breite, Strichart und die Form von Enden und Ecken. <code>Versatz</code> verschiebt die gezeichnete Linie seitlich, damit beide Richtungen einer Straße sichtbar sind; Klicken und Fangen verwenden weiterhin die Linie selbst. |
| <code>Randlinie</code> | Ein Rand an beiden Seiten der Linie, wie ihn Straßen auf vielen Karten haben. |
| <code>Pfeile</code> | Symbole, die sich entlang der Linie wiederholen, siehe [Pfeile](#arrows). |
| <code>Marker</code> | Ein Symbol oder Kreis in der Mitte jeder Linie, siehe [Marker auf Polygonen und Linien](#markers-on-polygons-and-lines). |
| <code>Beschriftung</code> | Text entlang oder auf jeder Linie, siehe [Beschriftungen](#labels). |

### Pfeile {#arrows}

<code>Symbol</code> wählt das Symbol: den Pfeil von GOAT oder ein beliebiges Symbol, etwa ein Bahnsymbol. Ist <code>Mit der Linie drehen</code> eingeschaltet, zeigt das Symbol entlang der Linie; ausgeschaltet bleibt es aufrecht, so wie ein Baum oder ein Bussymbol stehen soll. <code>Position</code> wiederholt es entlang der Linie oder setzt es in die Mitte, an den Anfang oder an das Ende.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/line_arrows_de.webp').default} alt="Ein Linien-Layer mit Pfeilen entlang der Linien und den Einstellungen der Pfeile" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

### Marker auf Polygonen und Linien {#markers-on-polygons-and-lines}

Schalten Sie <code>Marker</code> mit dem Schalter in seinem Editor ein, um einen Marker auf jedes Polygon zu setzen, dorthin, wo seine Beschriftung steht, und auf jede Linie, in ihre Mitte: zum Beispiel ein Schulsymbol auf dem Schulgelände oder einen Kreis, der mit der Einwohnerzahl jedes Stadtteils wächst. Er hat die Einstellungen des Markers von Punkten (siehe [Symbole und Markerformen](#icons-and-marker-shapes)), und seine Größe und Farbe können einem Feld folgen. Um ihn nur auf manchen Objekten zu zeigen, [gestalten Sie ihre Klasse](#style-one-class) und schalten Sie <code>Marker</code> dort ein.

## Punkte {#points}

| Zeile | Was sie bewirkt |
| ----- | --------------- |
| <code>Größe</code> | Die Größe des Markers, direkt im Abschnitt eingestellt. |
| <code>Füllung</code> | Farbe und Deckkraft des Markers. Ausgeschaltet werden die Marker hohl gezeichnet, nur mit Umriss und Symbol. |
| <code>Umriss</code> | Der Rand des Markers. |
| <code>Symbol</code> | Ein Symbol auf dem Marker und die Form des Markers, siehe [Symbole und Markerformen](#icons-and-marker-shapes). Ausgeschaltet erscheinen einfache Kreise. |
| <code>Beschriftung</code> | Text neben jedem Punkt, siehe [Beschriftungen](#labels). |

### Symbole und Markerformen {#icons-and-marker-shapes}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie im Abschnitt <code>Punkte</code> auf <code>Symbol</code> und dann auf die Zeile <code>Symbol</code>. Die Symbolauswahl öffnet sich mit den Tabs <code>Symbole</code>, <code>Emoji</code> und <code>Eigene</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie auf ein Symbol. Wählen Sie unter <code>Form</code> den Marker, auf dem es sitzt, etwa einen Kreis oder einen Pin, oder <code>Nur Symbol</code> ohne Marker.</div>
</div>

Für ein eigenes Symbol ziehen Sie ein Bild auf den Tab <code>Eigene</code> (SVG, PNG, JPEG, WebP, BMP oder ICO, quadratisch, mit transparentem Hintergrund, bis 4 MB). Hochgeladene Symbole und Emoji behalten ihre eigenen Farben.

:::tip
Um jeder Kategorie ein eigenes Symbol zu geben, legen Sie das Symbol [nach Klassen](#style-by-data) eines Feldes fest.
:::

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/icon_picker_de.webp').default} alt="Die Symbolauswahl eines Punkt-Layers mit einer gewählten Markerform und einem gewählten Symbol" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

### Wie Punkte gezeichnet werden {#how-points-are-drawn}

Im Abschnitt <code>Allgemein</code> eines Punkt-Layers legt <code>Darstellen als</code> fest, wie die Punkte erscheinen:

| Option | Was sie zeichnet |
| ------ | ---------------- |
| <code>Punkte</code> | Jedes Objekt als eigenes Symbol (Standard). |
| <code>Heatmap</code> | Die Punktdichte als Farbfläche. |
| <code>Cluster</code> | Nahe Punkte werden zu einem Symbol mit ihrer Anzahl zusammengefasst. |
| <code>H3-Sechsecke</code> | Die Punkte je Sechseck gezählt oder summiert. |

Heatmap, Cluster und Sechsecke fügen jeweils einen Abschnitt mit ihren Einstellungen hinzu. Bei Heatmap und Sechsecken legt die Zeile <code>Punkte</code> fest, ab welcher Zoomstufe stattdessen die einzelnen Punkte erscheinen, bei Clustern die Zeile <code>Bis</code>, bis zu welcher Zoomstufe Punkte zusammengefasst werden; solange sie nie erscheinen, sind die Abschnitte <code>Punkte</code>, <code>Regeln</code> und <code>Popup</code> ausgeblendet.

#### Heatmap {#heatmap}

<code>Gewichtung</code> zählt jeden Punkt einmal oder gewichtet ihn nach einem Zahlenfeld. <code>Radius</code> und <code>Intensität</code> legen fest, wie weit sich jeder Punkt ausbreitet und wie stark die Fläche wird.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/heatmap_de.webp').default} alt="Derselbe Punkt-Layer als Heatmap gezeichnet" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

#### Cluster {#clusters}

<code>Wert</code> ist die Anzahl der Punkte oder Summe, Mittelwert, Minimum oder Maximum eines Zahlenfeldes: die gezeigte Zahl und wonach die Kreise wachsen. <code>Abstand für Cluster</code> legt fest, wie nah Punkte beieinanderliegen müssen, um zusammengefasst zu werden, und <code>Bis</code> die Zoomstufe, bis zu der das geschieht. Steht <code>Aussehen</code> auf <code>Wie die Punkte</code>, zeigt jeder Cluster den Marker der Punkte, und zwar den der Kategorie, die die meisten seiner Punkte haben. Cluster funktionieren für Layer bis 100.000 Objekte; für größere Layer verwenden Sie eine Heatmap oder H3-Sechsecke.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/clusters_de.webp').default} alt="Derselbe Punkt-Layer als Cluster mit Anzahlen gezeichnet" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

#### H3-Sechsecke {#h3-hexagons}

<code>Wert</code> ist die Anzahl der Punkte oder Summe oder Mittelwert eines Zahlenfeldes, gefärbt mit einer Palette, stufenlos oder in Klassen. Steht <code>Größe</code> auf <code>Automatisch</code>, werden die Sechsecke beim Hineinzoomen kleiner. <code>Höhe</code> hebt sie als Säulen an, siehe [Höhe](#height).

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/h3_de.webp').default} alt="Derselbe Punkt-Layer als H3-Sechsecke gezeichnet, flach und mit einer Höhe" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>
<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/h3_3d_de.webp').default} alt="Derselbe Punkt-Layer als H3-Sechsecke gezeichnet, flach und mit einer Höhe" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Beschriftungen {#labels}

Punkte, Linien und Polygone haben jeweils eine Zeile <code>Beschriftung</code>: Text auf jedem Objekt, aus einem Feld oder aus einem eigenen Text.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie auf <code>Beschriftung</code> und schalten Sie sie mit dem Schalter im Kopf des Editors ein.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie auf <code>Text</code> und wählen Sie ein Feld oder oben in der Liste <code>Eigener Text</code> (siehe unten).</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Legen Sie <code>Größe</code> und <code>Farbe</code> fest. <code>Auto</code> wählt die Farben von Text und Halo so, dass die Beschriftung auf der Grundkarte lesbar bleibt.</div>
</div>

| Zeile | Was sie bewirkt |
| ----- | --------------- |
| <code>Halo</code> | Ein Rand um die Buchstaben, der sie auf unruhigem Hintergrund lesbar hält. |
| <code>Textstil</code> | Schrift, Schreibweise, Zeichenabstand, Zeilenhöhe und die Breite, bei der lange Beschriftungen umbrechen. |
| <code>Zahlen</code> | Bei einem Zahlenfeld: Dezimalstellen, Tausendertrennzeichen, Abkürzungen wie 12,3k sowie ein Präfix oder Suffix wie € oder km². |
| <code>Platzierung</code> | Wo die Beschriftungen stehen, siehe [Platzierung der Beschriftung](#label-position). |

**Eigener Text.** Setzen Sie unter <code>Vorlage</code> Felder in geschweifte Klammern, zum Beispiel <code>{"{name}"}, {"{population}"} Einwohner</code>. Die Karte zeigt den neuen Text, sobald Sie das Feld verlassen oder <code>Strg</code> + <code>Enter</code> drücken (<code>Cmd</code> + <code>Enter</code> auf dem Mac); <code>Enter</code> allein beginnt eine neue Zeile in der Beschriftung, und <code>Zeilenstile</code> legt Größe, Farbe und Schrift jeder Zeile fest.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/label_editor_de.webp').default} alt="Der Editor Beschriftung mit einem gewählten Feld und einem Halo, und die Beschriftungen auf der Karte" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

### Platzierung der Beschriftung {#label-position}

- <code>Position</code>: <code>Automatisch</code> wählt für jede Beschriftung eine freie Seite. Eine feste Seite, etwa <code>Oben</code>, hält jede Beschriftung dort und lässt eine Beschriftung weg, die sich überschneiden würde. Linien bieten außerdem <code>Entlang der Linie</code> und beginnen damit; Polygone mit einer [Höhe](#height) setzen ihre Beschriftungen auf die Dächer.
- <code>Überlappen</code>: Ausgeschaltet werden Beschriftungen weggelassen, die sich überschneiden würden; das hält die Karte übersichtlich. Eingeschaltet wird jede Beschriftung gezeichnet.
- <code>Priorität</code>: welche Beschriftungen bei Überschneidungen zuerst bleiben, etwa die Städte mit den meisten Einwohnern.

:::tip
Eine Beschriftung kann je Klasse verschieden sein, etwa größer für Hauptstraßen: [Gestalten Sie die Klasse](#style-one-class) und geben Sie ihr eine eigene Beschriftung. Größe und Farbe können sich auch [nach Zoom](?mode=by-zoom#style-by-data) ändern.
:::

## Höhe (3D) {#height}

Polygone und H3-Sechsecke können in der [3D-Ansicht](../map_interface.md#3d-view) der Karte als Körper stehen.

Klicken Sie im Abschnitt <code>Polygone</code> auf <code>Höhe</code> und schalten Sie sie ein. <code>Oberkante</code> legt fest, wie hoch jedes Polygon steht: eine Höhe für alle, nach Zoom, nach Klassen, im Verhältnis zu einem Zahlenfeld (<code>Nach Attribut</code>) oder die Höhen, die ein Feld enthält (<code>Feldwerte</code>). Felder mit Namen wie `height`, `building_levels` oder `floors` werden zuerst vorgeschlagen; für ein Feld, das Geschosse zählt, stellen Sie <code>Einheit</code> auf <code>Geschosse × 3 m</code>. <code>Unterkante</code> hebt den Körper vom Boden ab, etwa für eine Brücke.

Bei H3-Sechsecken macht <code>Höhe</code> in ihrem Abschnitt die Sechsecke zu Säulen, so hoch wie ihr Wert.

- Ein angehobener Layer zeichnet kein Füllmuster; sein Umriss bleibt am Boden, und seine Beschriftungen stehen auf den Dächern.
- Wird eine Höhe gesetzt, während die Karte in 2D ist, wechselt sie zu 3D.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/height_3d_de.webp').default} alt="Polygone, nach einem Höhenfeld in 3D extrudiert, mit geöffnetem Editor Höhe" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Nach Daten gestalten {#style-by-data}

Fast jede Farbe, Größe, Breite und jedes Symbol kann einem Feld folgen, sich mit dem Zoom ändern oder einen Wert je Klasse eines Feldes annehmen. Die kleine Schaltfläche rechts neben einer Eigenschaft zeigt, wie ihr Wert festgelegt wird; klicken Sie darauf, um eine andere Art zu wählen:

| Option | Was sie bewirkt |
| ------ | --------------- |
| <code>Fest</code> | Ein Wert für alle Objekte. |
| <code>Nach Zoom</code> | Der Wert ändert sich mit dem Zoom. Siehe [Nach Zoom](?mode=by-zoom#style-by-data). |
| <code>Nach Attribut</code> | Ein Farbverlauf über ein Zahlenfeld oder eine Größe im Verhältnis zu einem Zahlenfeld. Siehe [Nach Attribut](?mode=by-attribute#style-by-data). |
| <code>Feldwerte</code> | Der Wert des Feldes, wie er ist, etwa ein Textfeld mit Farben wie `#2166ac` oder ein Zahlenfeld für die Drehung eines Symbols. |
| <code>Nach Klassen</code> | Ein Wert je Kategorie oder Bereich eines Feldes. Siehe [Nach Klassen](#style-by-data). |

Das Menü zeigt nur die Optionen, die die Eigenschaft erlaubt. Um Objekte zu ändern, die eine Bedingung auf mehreren Feldern erfüllen, verwenden Sie [Regeln](./rules.md).

<Tabs queryString="mode">
  <TabItem value="by-zoom" label="Nach Zoom" className="tabItemBox">

### Nach Zoom {#by-zoom}


Wählen Sie neben einer Eigenschaft <code>Nach Zoom</code>. Klicken Sie im Diagramm, um eine Stufe hinzuzufügen, ziehen Sie sie, um sie zu verschieben, und legen Sie ihren <code>Wert</code> fest. <code>Übergang</code> legt fest, ob sich der Wert zwischen den Stufen allmählich ändert oder an jeder Stufe springt (<code>Gestuft</code>).

Um beides zu verbinden, legen Sie eine Größe zuerst <code>Nach Attribut</code> und dann <code>Nach Zoom</code> fest: Jede Stufe behält das Feld, mit eigenem kleinstem und größtem Wert, etwa für größere Kreise beim Hineinzoomen.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/width_by_zoom_de.webp').default} alt="Eine Linienbreite Nach Zoom mit den Zoomstufen" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

  </TabItem>
  <TabItem value="by-attribute" label="Nach Attribut" className="tabItemBox">

### Nach Attribut {#by-attribute}


<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie auf die Schaltfläche neben einer Eigenschaft, zum Beispiel <code>Farbe</code> im Editor <code>Füllung</code>, und wählen Sie <code>Nach Attribut</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Wählen Sie unter <code>Feld</code> ein <strong>Zahlenfeld</strong>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Wählen Sie bei einer Farbe eine <code>Palette</code> (siehe <a href="#color-palettes">Farbpaletten</a>), bei einer Größe oder Breite <code>Kleinster Wert</code> und <code>Größter Wert</code>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Wählen Sie unter <code>Skala</code> <code>Linear</code>, <code>Quadratwurzel</code> (die übliche Wahl für Kreise, die dann mit der Fläche wachsen) oder <code>Logarithmisch</code> (für Werte über mehrere Größenordnungen).</div>
</div>

Der Bereich folgt den Daten, wenn sie sich ändern. Um ihn festzuhalten, schalten Sie <code>Fester Bereich</code> ein und geben ihn ein; Werte außerhalb erhalten die Endwerte. <code>Keine Daten</code> legt das Aussehen von Objekten ohne Wert fest.

  </TabItem>
  <TabItem value="by-classes" label="Nach Klassen" default className="tabItemBox">

### Nach Klassen {#by-classes}


<Video src={require('/img/map/layer_style/classes_de.mp4').default} alt="Eine Füllfarbe wird von Fest auf Nach Klassen nach einem Feld umgestellt" />


Nach Klassen teilt die Werte eines Feldes in Klassen und gibt jeder Klasse eine eigene Farbe, Größe, Breite, ein Muster oder Symbol.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie auf die Schaltfläche neben einer Eigenschaft und wählen Sie <code>Nach Klassen</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Wählen Sie ein Text-, Zahlen- oder Wahr/Falsch-Feld. Datumsfelder lassen sich nicht klassifizieren.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Wählen Sie die <code>Methode</code> (siehe <a href="#data-classification-methods">Klassifizierungsmethoden</a>), die Anzahl der <code>Klassen</code> und eine <code>Palette</code> oder einen <code>Bereich</code>. Ein Zahlenfeld beginnt mit <code>Quantile</code> und 5 Klassen, ein Textfeld mit <code>Kategorien</code> und seinen 8 häufigsten Werten (<code>Top 8</code>).</div>
</div>

Bei einem Zahlenfeld zeigt ein Histogramm die Klassengrenzen: Ziehen Sie eine Grenze, um sie zu verschieben, und die Klassen werden zu <code>Manuelle Grenzen</code>.

#### Die Klassenliste {#the-class-list}

Jede Klasse hat eine Zeile mit ihrem Wert, ihrem Namen, der Zahl der Objekte darin, einem Auge zum Ausblenden und einem Stift, um [die Klasse zu gestalten](#style-one-class). Klicken Sie auf den Wert, um ihn zu ändern, und geben Sie einen Namen ein, der statt des Bereichs in der Legende erscheint, etwa <code>Hoch</code>. <code>Andere</code> umfasst Werte in keiner Klasse, <code>Keine Daten</code> Objekte ohne Wert.

Bei <code>Kategorien</code> klicken Sie auf den Namen einer Klasse, um ihre Werte zu wählen, und ziehen Klassen, um sie neu anzuordnen; die Legende folgt. Klassen, die Sie von Hand ändern, bleiben, wenn sich die Daten ändern.

GOAT berechnet die Klassen aus den Objekten, die der [Filter](../filter.md) des Layers behält, und rundet ihre Grenzen, sodass sie rund lesen: Aus `1.957,385` wird `2.000`. Ändern Sie den Filter später, bleiben die Klassen, und das Panel weist darauf hin; ein Filter in einem Dashboard oder auf einer öffentlichen Karte ändert sie nie.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/class_list_de.webp').default} alt="Die Klassenliste einer Klassifizierung nach Quantilen, mit den Anzahlen und den Aktionen zum Bearbeiten" style={{ maxHeight: "auto", maxWidth: "316px", objectFit: "cover"}}/>
</div>

#### Klassifizierungsmethoden {#data-classification-methods}

| Methode | Wie sie die Klassen bildet | Geeignet für |
| ------- | -------------------------- | ------------ |
| <code>Kategorien</code> | Eine Klasse pro Wert. | Text- und Wahr/Falsch-Felder oder Zahlen, die Codes sind. Die einzige Methode für Text- und Wahr/Falsch-Felder. |
| <code>Quantile</code> | Etwa gleich viele Objekte in jeder Klasse ([Quantil](https://www.plan4better.de/de/glossar/quantilklassifizierung)). | Rangfolgen; ergibt ungleiche Wertebereiche. |
| <code>Gleiche Intervalle</code> | Klassen gleicher Breite ([Gleiche Intervalle](https://www.plan4better.de/de/glossar/gleiche-intervalle)). | Gleichmäßig verteilte Werte; bei schiefen Daten bleiben manche Klassen leer. |
| <code>Natürliche Unterbrechungen</code> | Grenzen dort, wo die Werte springen (Jenks). | Werte, die Gruppen bilden. |
| <code>Standardabweichung</code> | Klassen um den Mittelwert ([Standardabweichung](https://www.plan4better.de/de/glossar/standardabweichung-klassifizierung)). | Zeigen, wie weit Objekte vom Durchschnitt entfernt liegen; am besten bei normalverteilten Daten. |
| <code>Head/Tail-Breaks</code> | Für Werte, bei denen wenige sehr groß sind. | Schiefe Daten, bei denen die Extreme zählen. |
| <code>Geometrische Intervalle</code> | Klassen, die um denselben Faktor breiter werden. Nur für Felder, deren Werte alle über 0 liegen. | Werte, die über Größenordnungen wachsen, etwa Einwohnerzahlen oder Preise. |
| <code>Manuelle Grenzen</code> | Sie geben die Untergrenze jeder Klasse ein. | Eigene Schwellenwerte, gleich über mehrere Karten. |

Bei <code>Manuelle Grenzen</code> bleibt die Zahl der Klassen, wie sie ist: Um sie zu ändern, wählen Sie eine andere Methode, legen die Anzahl fest und geben die Grenzen erneut ein. Teilen viele Objekte denselben Wert, bildet eine Methode unter Umständen weniger Klassen als gewählt; ein Hinweis nennt den Grund.

#### Mehrere Klassifizierungen {#several-classifications}

Ein Layer kann mehrere Klassifizierungen haben, zum Beispiel die Füllfarbe nach Flächennutzung und die Umrissbreite nach Fläche. Wo zwei dieselbe Eigenschaft setzen, gewinnt die spätere; ihre Reihenfolge ändern Sie in der [Legende](./legend.md) unter <code>Reihenfolge</code>.

#### Eine Klasse gestalten {#style-one-class}

Eine Klasse kann eine eigene Füllung, einen Umriss, ein Symbol, eine Beschriftung oder einen Zoombereich erhalten.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie im Kopf des Abschnitts <code>Polygone</code>, <code>Linien</code> oder <code>Punkte</code> auf <code>Alle Objekte</code> und wählen Sie eine Klasse.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Ändern Sie die Zeilen wie gewohnt: Die Änderungen gelten nur für diese Klasse, und ein Punkt markiert, was sich von allen Objekten unterscheidet. <code>Zurücksetzen</code> im Menü einer Eigenschaft gibt ihr wieder den Wert aller Objekte.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Klicken Sie auf <code>Alle Objekte</code>, um wieder den ganzen Layer zu bearbeiten.</div>
</div>

Ein Teil, der für den ganzen Layer ausgeschaltet ist, bleibt in jeder Klasse aus. Damit Klassen ihn einschalten können, verwenden Sie <code>Pro Klasse erlauben</code> im Editor der Klasse.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/class_open_de.webp').default} alt="Eine im Symbol-Abschnitt geöffnete Klasse mit eigenem Umriss und der Skala Sichtbar der Klasse" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

  </TabItem>
</Tabs>

### Farbpaletten {#color-palettes}

Klicken Sie in einem Editor auf <code>Palette</code>, um die Palettenauswahl zu öffnen. Ihre Tabs zeigen die Arten von Paletten, die zur Einstellung passen: <code>Sequenziell</code> und <code>Divergierend</code> immer, <code>Kategorien</code> nur bei einer Klassifizierung mit der Methode <code>Kategorien</code>. <code>Alle</code> listet alle Arten zusammen, mit der Gruppe <code>Wissenschaft und Gelände</code>: Viridis, Elevation, Magma, Cividis, Inferno, Plasma, Terrain, Hypsometric tints und NDVI.

| Art | Beispiel | Geeignet für |
| :-: | -------- | ------------ |
| <code>Sequenziell</code> | <img src={require('/img/map/layer_style/palettes_sequential.webp').default} alt="Sequenzielle Paletten" style={{ maxWidth: "296px" }}/> | **Werte in einer Reihenfolge**, etwa steigende oder fallende Zahlen. |
| <code>Divergierend</code> | <img src={require('/img/map/layer_style/palettes_diverging.webp').default} alt="Divergierende Paletten" style={{ maxWidth: "296px" }}/> | **Werte um einen Mittelpunkt**, etwa positive und negative Werte. |
| <code>Kategorien</code> | <img src={require('/img/map/layer_style/palettes_qualitative.webp').default} alt="Paletten für Kategorien" style={{ maxWidth: "296px" }}/> | **Unterschiedliche Kategorien** ohne Reihenfolge. |

Die Zeile über den Streifen nennt die Palette unter dem Mauszeiger und ihre Art; <code>Verwendet</code> markiert die gerade gewählte Palette. Die Pfeil-Schaltfläche (<code>Umkehren</code>) dreht die Farben um. Geordnete Kategorien, etwa Reisezeiten, können auch eine sequenzielle Palette erhalten.

Um einzelne Farben einer Palette zu ändern, bearbeiten Sie sie in der Liste unter der Zeile <code>Palette</code> im Editor. Die Palette wird dann zu <code>Meine Farben</code> (<code>Eigene Farben</code>) und erscheint in der Auswahl unter <code>Eigene</code>.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/palette_picker_de.webp').default} alt="Die Palettenauswahl einer Klassifizierung nach Kategorien, unter Alle" style={{ maxWidth: "316px" }}/>
</div>
