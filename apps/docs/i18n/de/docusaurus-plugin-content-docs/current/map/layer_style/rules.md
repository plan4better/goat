---
description: "Fügen Sie dem Stil eines Layers Regeln hinzu: Bedingungen auf beliebigen Feldern, die die passenden Objekte ausblenden, bei weniger Zoomstufen zeigen oder ihnen eine eigene Füllung, einen Umriss, ein Symbol oder eine Beschriftung geben, angewendet in der Reihenfolge der Liste nach den Klassifizierungen."
sidebar_position: 2
---

# Regeln

**Eine Regel ändert die Objekte, die eine Bedingung erfüllen.** Verwenden Sie sie für das, was eine [Klassifizierung](./style.md#style-by-data) nicht ausdrücken kann: mehrere Felder auf einmal, ein Schwellenwert neben Kategorien oder leere Werte. Blenden Sie zum Beispiel geplante Objekte unter Zoom 13 aus, oder zeichnen Sie Straßen im Bau gestrichelt.

Regeln gelten nach den Klassifizierungen, in der Reihenfolge der Liste: Wo zwei Regeln dieselbe Eigenschaft ändern, gewinnt die weiter unten in der Liste.

## Wie man eine Regel hinzufügt {#how-to-add-a-rule}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie im Abschnitt <code>Regeln</code> auf <code>Regel hinzufügen</code> (das Plus).</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie unter <code>Wenn</code> auf <code>Bedingung hinzufügen</code>, wählen Sie ein Feld und legen Sie die Bedingung fest wie beim <a href="../filter#nach-attributen-filtern">Filtern</a>. Bei mehreren Bedingungen wählen Sie <code>Alle erfüllt</code> oder <code>Eine erfüllt</code>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Klicken Sie auf <code>Regel hinzufügen</code>, geben Sie unter <code>Name</code> einen Namen ein und wählen Sie unter <code>Dann</code>, was sie bewirkt.</div>
</div>

<Video src={require('/img/map/layer_style/rules_de.mp4').default} alt="Eine Regel mit einer Bedingung wird hinzugefügt und erhält dann einen eigenen Umriss" />

## Was eine Regel bewirken kann {#what-a-rule-can-do}

- <code>Anzeigen</code>: aus blendet die passenden Objekte aus.
- <code>Zoomstufen</code>: zeigt die passenden Objekte bei weniger Zoomstufen als den Layer selbst.
- <code>In der Legende</code>: aus lässt die Regel in der [Legende](./legend.md) weg.
- <code>Passende Objekte gestalten</code>: gibt ihnen eine eigene Füllung, einen Umriss, ein Symbol oder eine Beschriftung, wie bei [einer Klasse](./style.md#style-one-class).

## Regeln verwalten {#manage-rules}

- Jede Zeile zeigt den Namen der Regel und was sie ändert. Ein Klick darauf öffnet die Regel zum Bearbeiten.
- Mit den Pfeilen neben einer Zeile verschieben Sie die Regel nach oben oder unten. Spätere Regeln gewinnen, daher legt die Reihenfolge fest, welche Regel gilt.
- Eine Bedingung, die die Zeilen nicht darstellen können, öffnet sich als CQL2-Text (<code>Als CQL2 bearbeiten</code>).

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/rules_three_de.webp').default} alt="Der Abschnitt Regeln mit drei Regeln, die zeigen, was jede ändert, und den Pfeilen zum Verschieben" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>
