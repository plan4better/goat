---
description: "Gestalten Sie Rasterdateien und Kartendienste: Stellen Sie ein Raster als Bild, Farbskala, Kategorien oder Schummerung dar, berechnen Sie Bandindizes wie NDVI, wählen Sie einen WMS-Stil und legen Sie Glättung, Anpassungen, Keine Daten, Legende und Popup fest."
sidebar_position: 6
---

# Raster-Layer

**Rasterdateien und Kartendienste haben ein eigenes Stil-Panel.** Statt Füllung und Umriss wird eine Rasterdatei aus ihren Zellwerten gezeichnet: als Bild, Farbskala, Kategorien oder Schummerung. Ein Kartendienst (WMS, WMTS oder XYZ) liefert fertige Bilder in seinem eigenen Stil.

| Layer | Abschnitte, von oben nach unten |
| ----- | ------------------------------- |
| **Rasterdatei** | <code>Allgemein</code>, ein Abschnitt für ihre Farben, <code>Layer</code>, <code>Legende</code>, <code>Popup</code> |
| **Kartendienst** | <code>Allgemein</code> (nur bei einem WMS-Dienst mit mehreren Stilen), <code>Layer</code>, <code>Legende</code> |

Um es zu öffnen, klicken Sie im <code>Layer</code>-Panel auf Ihren Layer. Raster haben keine [Regeln](./rules.md).

## Wie ein Raster gezeichnet wird {#draw-as}

In <code>Allgemein</code> legt <code>Darstellen als</code> fest, wie die Zellen gezeichnet werden:

| Option | Was sie zeichnet |
| ------ | ---------------- |
| <code>Bild</code> | Die Zellen wie gespeichert: die Bänder (<code>Echtfarben</code>, <code>Falschfarben</code> oder <code>Eigene</code>) oder die eigene Farbtabelle der Datei. |
| <code>Farbskala</code> | Eine Palette über die Zellwerte, stufenlos oder in Klassen, etwa für Höhen. |
| <code>Kategorien</code> | Eine Farbe je Zellwert, etwa für die Landbedeckung. |
| <code>Schummerung</code> | Schattiertes Relief aus Höhendaten, mit oder ohne Farben. |

Bei den anderen Optionen als <code>Bild</code> wählt <code>Band</code> das Band, das gezeichnet wird. Bei einer Farbskala oder einer Schummerung bietet es auch die Indizes <code>NDVI</code> (Vegetation), <code>NDMI</code> (Feuchte) und <code>NDWI</code> (Wasser) sowie <code>Formel</code> für eine eigene Berechnung aus den Bändern, etwa <code>(b1 - b2) / (b1 + b2)</code>.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/raster_draw_as_de.webp').default} alt="Ein Raster-Layer mit geöffnetem Menü Darstellen als" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

- **Farbskala.** <code>Aus den Daten</code> setzt den Bereich auf das 2. bis 98. Perzentil des Bands. Ziehen Sie die Enden oder die Klassengrenzen im Histogramm, um sie anzupassen. <code>Außerhalb</code> zeichnet Zellen jenseits des Bereichs in den Endfarben oder lässt sie weg. Die Paletten sind die der [Vektor-Layer](./style.md#color-palettes).
- **Kategorien.** Jeder Wert erhält eine eigene Klasse; eine Datei mit Farbtabelle behält ihre Farben. Benennen Sie die Klassen um, färben Sie sie neu, blenden Sie sie aus oder ordnen Sie sie neu an; die Legende folgt.
- **Schummerung.** Legen Sie fest, woher das Licht kommt, wie hoch es steht und die <code>Stärke</code> der Schattierung, und optional Farben darunter.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/raster_color_range_de.webp').default} alt="Ein Höhenraster, mit einer Farbskala gezeichnet, und sein Editor der Farbskala" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Kartendienste {#map-services}

Ein Kartendienst liefert fertige Bilder, gezeichnet im Stil des Dienstes. Bietet ein WMS-Dienst mehrere Stile an, wählen Sie einen unter <code>Stil des Dienstes</code> in <code>Allgemein</code>. Seine Legende zeigt das Legendenbild des Dienstes, wenn er eines hat.

## Layer-Einstellungen {#layer-settings}

Der Abschnitt <code>Layer</code> hat <code>Deckkraft</code>, <code>Mischmodus</code>, <code>Sichtbar</code> und <code>Position</code> wie bei [Vektor-Layern](./layer_settings.md). <code>Mischmodus</code> ist ausgegraut, solange eine Farbskala, Kategorien oder eine Schummerung die Farben zeichnen. Außerdem hat der Abschnitt:

- <code>Glättung</code>: <code>Weich</code> oder <code>Scharf</code>. Kategorien bleiben immer scharf.
- <code>Anpassungen</code> (nur bei <code>Darstellen als</code> <code>Bild</code>): <code>Helligkeit</code>, <code>Kontrast</code>, <code>Sättigung</code> und <code>Farbton</code>. Beim Wechsel zu einer anderen Darstellung werden sie zurückgesetzt.
- <code>Keine Daten</code> (Rasterdateien): Zellwerte, die transparent gezeichnet werden. Wählen Sie einen auf der Karte oder geben Sie ihn ein; ohne Eingabe gilt der Keine-Daten-Wert der Datei.

Ein neu hinzugefügtes Raster, das mit einer Farbskala, Kategorien oder einer Schummerung gezeichnet wird, beginnt <code>Unter den Beschriftungen der Grundkarte</code>, sodass Ortsnamen darüber lesbar bleiben.

## Legende {#legend}

Die Legende zeigt die Farbskala, die Klassen oder die Kategorien des Rasters. Unter <code>Inhalt</code> der [Legende](./legend.md) fügt <code>Einheit</code> eine Einheit wie m oder dB(A) hinzu, die auch das Popup verwendet, und bei einer Farbskala ersetzen <code>Beschriftung des niedrigsten Werts</code> und <code>Beschriftung des höchsten Werts</code> ihre Endwerte.

## Popup {#popup}

Das Popup einer Rasterdatei zeigt den Wert der Zelle unter dem Mauszeiger, mit seiner Einheit und, wo vorhanden, dem Namen seiner Klasse oder Kategorie. Bei einer Datei mit mehreren Bändern wählt <code>Werte</code> das vom Stil verwendete Band oder alle Bänder. In Blöcken und HTML (siehe [Popup](./popup.md)) verwenden Sie die Felder <code>value</code>, <code>class</code> und <code>band_1</code>, <code>band_2</code> usw.

Ein Raster, das als Farbskala, Kategorien oder Schummerung dargestellt wird, öffnet sein Popup standardmäßig bei Klick; ein Bild hat keines, bis Sie es einschalten. Manche Raster können es nur bei Klick öffnen; dann bietet <code>Anzeigen bei</code> kein Überfahren an.
