---
description: "Zeigen Sie die Details eines Objekts bei Klick oder beim Überfahren in einem Popup an, aus Blöcken oder eigenem HTML, und legen Sie sein Layout fest."
sidebar_position: 5
---

# Popup

**Ein Popup zeigt die Details eines Objekts, wenn jemand darauf klickt oder es überfährt.** Sie bauen es im Abschnitt <code>Popup</code> des Stil-Panels aus Blöcken oder HTML.

## Ein Popup einrichten {#how-to-set-up-a-popup}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie im <code>Layer</code>-Panel auf Ihren Layer und gehen Sie zum Abschnitt <code>Popup</code> im Tab <code>Stil</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Wählen Sie unter <code>Anzeigen bei</code>, wann es sich öffnet: <code>Bei Klick</code>, <code>Nur beim Überfahren</code>, <code>Bei Klick und beim Überfahren</code> oder <code>Aus</code>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Klicken Sie auf <code>Inhalt</code>, dann auf <code>Block hinzufügen</code>, und wählen Sie die Blöcke (siehe unten). Mit den Pfeilen neben einem Block verschieben Sie ihn.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Klicken Sie auf <code>Darstellung</code>, um das <code>Layout</code> (neben dem Objekt oder <code>Angeheftet</code> in einer Ecke der Karte), die Größe und die Kopfzeile festzulegen. Schalten Sie <code>Vorschau</code> ein, um beim Bearbeiten das Popup eines Beispielobjekts zu sehen.</div>
</div>

| Block | Was er zeigt |
| ----- | ------------ |
| <code>Feldliste</code> | Die gewählten Felder als Tabelle oder Liste. <code>Zuerst zeigen</code> hält lange Listen kurz; der Rest öffnet sich mit "Mehr anzeigen". |
| <code>Text</code> | Formatierten Text mit eingefügten Feldwerten. |
| <code>Bild</code> | Ein Bild aus einem Feld mit Bildadressen oder aus einer Adresse. |
| <code>Schaltfläche</code> | Einen Link, gebildet aus den Werten des Objekts mit <code>{"{{feldname}}"}</code>. |
| <code>Abzeichen</code> | Den Wert eines Feldes als farbiges Abzeichen. |
| <code>Trenner</code> | Eine Linie zwischen Blöcken. |

## HTML-Modus {#html-mode}

Für ein eigenes Design stellen Sie im Editor <code>Inhalt</code> den <code>Modus</code> auf <code>HTML</code>; beim ersten Mal wandelt GOAT Ihre Blöcke in HTML um. Klicken Sie auf die Zeile <code>HTML</code>, um Ihr Markup neben einer Live-Vorschau zu schreiben, und fügen Sie Feldwerte mit <code>{"{{feldname}}"}</code> ein (tippen Sie <code>{"{{"}</code> für Vorschläge). Klicken Sie auf <code>Speichern</code>, um es zu übernehmen.

Für Raster-Layer siehe [Raster-Layer](./raster.md#popup).
