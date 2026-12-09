---
description: "Legen Sie im Abschnitt Layer des Stils fest, was für den ganzen Layer gilt: Deckkraft, Mischmodus, die Zoomstufen, bei denen er erscheint (0 bis 24, auch je Teil, Klasse und Regel), Zeichenreihenfolge, Position zwischen den Layern der Grundkarte und einen Zeitschieberegler."
sidebar_position: 3
---

# Layer-Einstellungen

**Der Abschnitt <code>Layer</code> des Stil-Panels enthält, was für den ganzen Layer gilt**: <code>Deckkraft</code>, <code>Mischmodus</code>, <code>Sichtbar</code>, <code>Zeichenreihenfolge</code>, <code>Position</code> und <code>Zeit</code>. Für Raster-Layer siehe [Raster-Layer](./raster.md#layer-settings).

Um ihn zu öffnen, klicken Sie im <code>Layer</code>-Panel auf Ihren Layer; der Abschnitt <code>Layer</code> steht im Tab <code>Stil</code> unter dem Symbol und <code>Regeln</code>.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/layer_section_de.webp').default} alt="Der Abschnitt Layer eines Polygon-Layers" style={{ maxHeight: "auto", maxWidth: "300px", objectFit: "cover"}}/>
</div>

## Deckkraft {#opacity}

Die Deckkraft des ganzen Layers.

## Mischmodus {#blend}

<code>Mischmodus</code> legt fest, wie sich die Farben des Layers mit der Grundkarte und den Layern darunter mischen.

| Modus | Was er bewirkt |
| ----- | -------------- |
| <code>Normal</code> | Verdeckt, was darunter liegt (Standard). |
| <code>Multiply</code> | Dunkelt ab, sodass Straßen und Namen darunter sichtbar bleiben. Weiß im Layer verschwindet. |
| <code>Screen</code> | Hellt auf; für dunkle Grundkarten gedacht. |
| <code>Luminosity</code> | Behält die Farben darunter und übernimmt die Helligkeit des Layers, etwa um ein Reliefbild über farbige Flächen zu legen. |
| <code>Plus lighter</code> | Addiert Licht, sodass der Layer auf einer dunklen Grundkarte leuchtet. |

Das Menü beschreibt die weiteren Modi mit jeweils einer Zeile. Für Punkte, die als Punkte, Heatmap oder Cluster dargestellt werden, gibt es die Zeile <code>Mischmodus</code> nicht, und Höhen werden immer ohne Mischmodus gezeichnet.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/blend_de.webp').default} alt="Derselbe Layer über einer Luftbild-Grundkarte in Normal und in Multiply, nebeneinander" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Sichtbar {#visible}

<code>Sichtbar</code> legt die Zoomstufen fest, bei denen der Layer gezeichnet wird, von **0 (Weltansicht) bis 24 (Straßenebene)**. Ein neuer Layer ist bei allen Zoomstufen sichtbar.

Klicken Sie auf <code>Sichtbar</code> und ziehen Sie die beiden Griffe der Skala. Ein Griff am Ende der Skala bedeutet: auf dieser Seite keine Grenze. Das Dreieck unter der Skala markiert den aktuellen Zoom der Karte; klicken Sie unter die Skala, um die Karte auf diese Stufe zu zoomen.

Teile des Symbols (etwa die Beschriftung), [Klassen](./style.md#style-one-class) und [Regeln](./rules.md) können den Bereich weiter einschränken, aber nie erweitern. Zeigen Sie zum Beispiel die Beschriftungen erst ab Zoom 13.

:::tip
Zeigen Sie detaillierte Objekte wie Gebäude oder [POIs](https://www.plan4better.de/de/glossar/point-of-interest) ab Zoom 14, regionale Daten wie Grenzen bei Zoom 8 bis 16 und Zusammenfassungen wie Heatmaps bis Zoom 14.
:::

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/visible_scale_de.webp').default} alt="Die Skala Sichtbar mit beiden gesetzten Griffen und dem Dreieck beim aktuellen Zoom" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Zeichenreihenfolge {#draw-order}

Welche Objekte oben liegen: wie in den Daten, die erste Klasse oben oder die kleinsten oder größten Werte eines Zahlenfeldes oben.

## Position {#position}

Wo der Layer zwischen den Layern der Grundkarte gezeichnet wird: <code>Oben</code>, <code>Unter den Beschriftungen der Grundkarte</code> oder <code>Unter den Straßen der Grundkarte</code>. Die Zeile erscheint nur auf der Projektseite; die Position gehört zum Layer in diesem Projekt, sie bleibt also, wenn Sie den Stil oder die Grundkarte wechseln.

## Zeit {#time}

<code>Zeit</code> fügt unter dem Layer im <code>Layer</code>-Panel einen Zeitschieberegler hinzu, der ein Jahresfeld oder ein Datumsfeld nach Jahr, Monat oder Tag durchgeht. Der Regler zeigt jeweils einen Schritt und beginnt beim neuesten.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/time_slider_de.webp').default} alt="Der Zeitschieberegler unter der Zeile eines Layers im Layer-Panel" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>
