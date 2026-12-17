---
description: "Richten Sie das Layer-Widget im Dashboard ein: Layer auswählen, Legende und Download erlauben, Baum- oder Tab-Layout, Zoom-Verhalten und Layer-Aktionen wählen."
sidebar_position: 1
---


# Information

Dieser Abschnitt **enthält Widgets, die Informationen über Ihre Projektlayer** und -komponenten bereitstellen. 

## Layer

<div class="step">
  <div class="step-number">1</div>
  <div class="content"><b>Ziehen Sie</b> das <code>Layer</code> Widget per <b>Drag & Drop</b> auf ein Panel.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie auf das <code>Layer</code> Widget, um den Bereich <b>Layer - Einstellungen</b> auf der rechten Seite zu öffnen.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Unter <code>Info</code> können Sie einen <code>Titel</code> und eine optionale <code>Beschreibung</code> für das Widget hinzufügen.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">
  Unter <code>Layer</code> wählen Sie mithilfe der Kontrollkästchen aus, welche Layer im Widget angezeigt werden sollen. Klicken Sie für jeden Layer auf das ⋮-Symbol, um layerspezifische Einstellungen aufzurufen:
  <ul>
    <li><code>In Legende anzeigen</code>: steuert, ob die Legende des Layers angezeigt wird</li>
    <li><code>Herunterladen</code>: erlaubt Betrachtern, die Daten dieses Layers herunterzuladen</li>
  </ul>
  Für Gruppen können Sie auf das Symbol klicken, um das <code>Symbol zu ändern</code>, und auf die ⓘ-Schaltfläche, um Gruppeninformationen hinzuzufügen oder zu bearbeiten (Markdown unterstützt).
  Unter einer Gruppe mit zwei oder mehr Layern wählen Sie, wie die Gruppe angezeigt wird: <code>Liste</code> zeigt ihre Layer wie bisher, <code>Chips</code>, <code>Slider</code> und <code>Dropdown</code> zeigen <b>jeweils einen Layer der Gruppe</b>. Wenn Sie einen Layer auswählen, wird er eingeblendet und die anderen Layer der Gruppe werden ausgeblendet. Darunter erscheint die Legende des angezeigten Layers. Aktivieren Sie <code>Abspielen</code>, um eine Wiedergabe-Schaltfläche hinzuzufügen, die die Layer nacheinander durchläuft. Betrachter des veröffentlichten Dashboards sehen von einer solchen Gruppe immer genau einen Layer. Aktivieren Sie bei einer Gruppe <code>Nur aufklappen, ohne Schalter</code>, um ihren Schalter zu entfernen: Betrachter öffnen sie über den Pfeil, eingeblendet wird erst ein Layer, den sie auswählen, und beim Zuklappen werden alle Layer der Gruppe ausgeblendet. Das eignet sich für eine Gruppe ergänzender Datensätze.
  </div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">
  Unter <code>Layout</code> konfigurieren Sie die Darstellung der Layer-Liste:
  <ul>
    <li><code>Layout-Stil</code>: <code>Baum</code> (hierarchische Liste) oder <code>Tabs</code> (Tab-Navigation)</li>
    <li><code>Schalterstil</code>: Symbol für den Ein-/Ausblenden-Schalter (<code>Augensymbol</code>, <code>Checkbox</code> oder <code>Schalter</code>)</li>
    <li><code>Schalter-Position</code>: <code>Links</code> oder <code>Rechts</code></li>
    <li><code>Suchleiste anzeigen</code>: Suchfeld oberhalb der Layer-Liste hinzufügen</li>
    <li>Wenn <code>Layout-Stil</code> auf <code>Tabs</code> gesetzt ist, erscheinen zusätzliche Optionen: <code>Gruppenname anzeigen</code>, <code>Gruppen-Symbole anzeigen</code> und <code>Alle-anzeigen-Schalter</code>. Wenn <code>Alle-anzeigen-Schalter</code> aktiviert ist, erscheint eine <strong>Alle anzeigen</strong>-Zeile oberhalb der Layer-Liste in jedem Tab, mit der Betrachter alle Layer des aktiven Tabs auf einmal ein- oder ausblenden können. Der Schalter verwendet denselben Stil (Augensymbol, Checkbox oder Schalter) wie der layerspezifische Sichtbarkeits-Schalter.</li>
    <li><code>Feldnamen ausblenden</code>: Feldnamen-Beschriftungen im Widget ausblenden</li>
  </ul>
  </div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Unter <code>Zoom-Verhalten</code> legen Sie fest, was passiert, wenn ein Layer außerhalb seines Zoombereichs liegt: <code>Ebenen ausblenden</code> oder <code>Ausgegraut anzeigen</code>.</div>
</div>

<div class="step">
  <div class="step-number">7</div>
  <div class="content">Unter <code>Layer-Aktionen</code> wählen Sie den <code>Aktionsmodus</code>: <code>Kompaktmenü</code> (Aktionen hinter einem ⋮-Symbol) oder <code>Direktaktionen</code> (Aktionen direkt angezeigt), und legen fest, welche Aktionen Betrachter pro Layer ausführen können: <code>Stil</code>, <code>Daten anzeigen</code>, <code>Eigenschaften</code>, <code>Zoomen auf</code>.</div>
</div>


