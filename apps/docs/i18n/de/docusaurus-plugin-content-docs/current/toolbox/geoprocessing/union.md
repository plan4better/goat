---
description: "Vereinigen Sie zwei Polygon-Layer samt aller Geometrien; Überlappungen werden geteilt und erhalten Attribute beider Layer, Feldnamen bleiben erhalten."
sidebar_position: 6
---

# Vereinigen

Mit diesem Werkzeug können Sie **die geometrische Vereinigung von Features aus zwei Layern berechnen**.

## 1. Erklärung

Kombiniert **Features aus zwei Polygon-Layern** zu einem einzigen Layer. Die Ausgabe enthält alle Geometrien aus beiden Eingaben (wie eine boolesche ODER-Operation). Wo sich Features überlappen, werden sie geteilt, und Attribute aus beiden Layern werden den überlappenden Bereichen zugeordnet. Nicht überlappende Bereiche behalten nur Attribute aus ihrem ursprünglichen Layer.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>

  <img src={require('/img/toolbox/geoprocessing/union.webp').default} alt="Buffer Types" style={{ maxHeight: "400px", maxWidth: "400px", objectFit: "cover"}}/>

</div> 

## 2. Beispiel-Anwendungsfälle

- Kombinieren zweier verschiedener Landnutzungsdatensätze zu einer einzigen umfassenden Karte.
- Zusammenführung von Zonierungsbezirken mit Schulbezirken zur Analyse aller einzigartigen Kombinationen von Verwaltungsgrenzen.

## 3. Wie verwendet man das Werkzeug?

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie auf <code>Werkzeuge</code> <img src={require('/img/icons/toolbox.png').default} alt="Options" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/>. </div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Unter dem Menü <code>Geoverarbeitung</code> klicken Sie auf <code>Vereinigen</code>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Wählen Sie den ersten <code>Eingabe-Layer</code>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Wählen Sie den zweiten Layer für <code>Überdeckungs-Layer</code>.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Lassen Sie unter <code>Feldnamen</code> die Option <code>Originalnamen (_2 bei Konflikt)</code> gewählt: Die Attribute aus dem Überdeckungs-Layer behalten ihre Namen, und ein Name, der im Ergebnis schon vorkommt, erhält das Suffix <code>_2</code> (dann <code>_3</code> usw.). Um sie zu kennzeichnen, geben Sie ein eigenes <code>Überdeckungs-Felder-Präfix</code> ein (standardmäßig leer). Vor dieser Option gespeicherte Schritte nummerieren einen Namen, den beide Layer haben, stattdessen mit <code>_1</code>.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Klicken Sie auf <code>Ausführen</code>, um die Vereinigung auszuführen. Das Ergebnis wird zur Karte hinzugefügt.</div>
</div>
