---
description: "Blenden Sie die Legende eines Layers ein oder aus, legen Sie Titel und Bildunterschrift fest, bestimmen Sie, was jede Klassifizierung zeigt und welche Klassen aufgeführt werden, und benennen Sie Klassen, statt ihre Werte zu zeigen."
sidebar_position: 4
---

# Legende

**GOAT zeichnet die Legende jedes Layers aus seinem Stil**, unter der Zeile des Layers im <code>Layer</code>-Panel, in Dashboards und in Drucklayouts. Im Abschnitt <code>Legende</code> des Stil-Panels legen Sie fest, ob sie erscheint und was sie enthält.

## Die Legende eines Layers einrichten {#how-to-set-up-a-layers-legend}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie im <code>Layer</code>-Panel auf Ihren Layer und gehen Sie zum Abschnitt <code>Legende</code> im Tab <code>Stil</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Mit <code>Anzeigen</code> blenden Sie die Legende ein oder aus. Unter <code>Darstellung</code> zeigt <code>Nur Name</code> den Namen des Layers ohne Einträge, etwa für ein Luftbild oder eine lange Liste von Kategorien.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Geben Sie unter <code>Titel</code> einen Titel ein; leer verwendet die Legende den Namen des Layers. Fügen Sie unter <code>Inhalt</code> eine <code>Bildunterschrift</code> hinzu, zum Beispiel die Datenquelle.</div>
</div>

## Was die Legende enthält {#what-the-legend-contains}

Die Legende führt auf, was die Karte zeichnet: ein Feld für einen Layer ohne Klassen, einen Eintrag je Klasse für jede [Klassifizierung](./style.md#style-by-data), einen Farbverlauf für eine Farbe [nach Attribut](./style.md?mode=by-attribute#style-by-data) und einen Eintrag je [Regel](./rules.md). Ausgeblendete Klassen und Regeln, die Objekte ausblenden, haben keinen Eintrag.

Unter <code>Inhalt</code> hat jede Klassifizierung:

- <code>In der Legende</code>: ausgeschaltet lässt sie weg.
- <code>Überschrift</code>: der Titel ihres Abschnitts, standardmäßig der Name des Feldes. Beim Ergebnis eines Werkzeugs schreibt GOAT sie, wenn das Werkzeug läuft, in der Sprache, in der Sie GOAT nutzen.
- <code>Einheit</code> und <code>Zahlen</code>: eine Einheit wie km² und das Zahlenformat der Klassengrenzen, mit den Formaten von Beschriftungen und Popups: Mit <code>Prozent</code> erscheint ein Anteil von 0,25 als <code>25 %</code>.
- <code>Reihenfolge</code>: die Reihenfolge der Abschnitte, zugleich die Reihenfolge, in der die Klassifizierungen gelten.

Für Raster-Layer siehe [Raster-Layer](./raster.md#legend).

## Welche Klassen sie aufführt {#which-classes-it-lists}

<code>Angezeigte Klassen</code> unter <code>Inhalt</code> bestimmt, welche Klassen die Legende aufführt:

- <code>Alle</code>: jede Klasse.
- <code>Vom Filter behaltene</code> (Standard): nur die Klassen, die unter dem [Filter](../filter.md) des Layers noch Objekte haben.
- <code>Im Kartenausschnitt</code>: nur die Klassen, die im aktuellen Kartenausschnitt gezeichnet sind. In einem Drucklayout zählt der Ausschnitt der verbundenen Karte.

## Namen statt Werten {#names-instead-of-values}

Eine Klasse wird mit ihren Werten oder ihrem Bereich aufgeführt, zum Beispiel <code>2.800 bis 3.600</code>. Um stattdessen <code>Niedrig</code> oder <code>Hoch</code> zu zeigen, geben Sie den Namen in der Klassenliste der Klassifizierung ein (siehe [Die Klassenliste](./style.md#the-class-list)). Eine Regel zeigt ihren Namen (<code>Name</code>).
