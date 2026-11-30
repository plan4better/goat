---
description: "Fügen Sie Layer per Upload, als neuen Layer, über eine gespeicherte Verbindung zu WFS, WMS, WMTS, XYZ oder COG, mit Daten aus OpenStreetMap oder Overture Maps, aus Ihren Datensätzen oder dem Katalog hinzu und ordnen oder gruppieren Sie sie."
sidebar_position: 2
---


import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';



# Layer

**Im Layer-Bereich können Layer hinzugefügt und organisiert werden**. Unter anderem kann die Layer-Reihenfolge angepasst, Layer aktiviert/deaktiviert, dupliziert, umbenannt, heruntergeladen und entfernt werden.

<iframe width="100%" height="500" src="https://www.youtube.com/embed/McjAUSq2p_k?si=2hh0hU10l95Tkjqt" title="YouTube video player" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>



## Wie Sie Ihre Layer verwalten

Das Layer Panel ist Ihre zentrale Anlaufstelle für die Organisation und Steuerung aller Daten in Ihrem GOAT-Projekt. Hier können Sie neue Datensätze hinzufügen, die Layer-Reihenfolge für eine optimale Visualisierung anordnen, verwandte Layer gruppieren und die Sichtbarkeit steuern. Dieser Abschnitt führt Sie durch alle wesentlichen Layer-Verwaltungsfunktionen, um Ihnen beim Erstellen gut organisierter und visuell effektiver Karten zu helfen.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layers/add_layer_de.webp').default} alt="Layer in GOAT hinzufügen" style={{ maxHeight: "flex", maxWidth: "flex", objectFit: "cover"}}/>
</div>

### Layer hinzufügen

Sie können Layer aus [verschiedenen Quellen](../data/dataset_types) zu Ihrer Karte hinzufügen:

**Neue Daten**

- **Datensatz hochladen**: ein Datensatz von Ihrem Gerät (GeoPackage, GeoJSON, Shapefile, KML, GML, CSV, XLSX, Parquet sowie [GTFS](https://www.plan4better.de/de/glossar/gtfs)- und [Overture](https://www.plan4better.de/de/glossar/overture-maps)-Archive)
- **Layer erstellen**: ein neuer, leerer Layer, in den Sie zeichnen
- **Daten verbinden**: ein Layer aus einer gespeicherten [Verbindung](../data/connections.md) zu einem WFS-, WMS-, WMTS-, XYZ-Kachel- oder COG-Dienst, Features aus OpenStreetMap oder Overture Maps für ein Gebiet, oder das Straßennetz oder ÖPNV-Netz von GOAT für ein Gebiet als Datenpaket

**Vorhandene Daten**

- **Meine Datensätze**: alles, was bereits in Ihren Bereichen liegt
- **Katalog**: fertige Datensätze von offiziellen Anbietern

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie in der linken Leiste auf <code>+ Layer hinzufügen</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Wählen Sie, woher der Layer stammt.</div>
</div>

<Tabs>
  <TabItem value="Upload" label="Datensatz hochladen" default className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Ziehen Sie eine Datei auf den Ablagebereich oder klicken Sie, um eine auszuwählen. Die unterstützten Formate stehen darüber.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Geben Sie dem Datensatz einen Namen und bei Bedarf eine Beschreibung. Bei CSV- oder XLSX-Dateien können Sie zusätzlich über <code>Spalten einrichten</code> das Arbeitsblatt wählen und angeben, ob die erste Zeile die Spaltennamen enthält.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Klicken Sie auf <code>Hochladen</code>.</div>
</div>

<div class="content"><strong>Straßennetze und GTFS-Feeds:</strong> ein GTFS- oder Overture-Archiv wird als [Datenpaket](../data/dataset_types#datensätze-aus-mehreren-layern) importiert, nicht als einzelner Layer. Bei einem ÖPNV-Feed werden Sie außerdem gebeten, ihn mit einem Straßennetz zu verknüpfen. Woher Sie diese Daten bekommen und was beim Import geschieht, steht unter [Netz-Datensätze](../data/builtin_datasets#eigene-netze-importieren).</div>

  </TabItem>
  <TabItem value="Create" label="Layer erstellen" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Geben Sie einen <strong>Layer-Namen</strong> ein, wählen Sie den <strong>Geometrietyp</strong> (<code>Punkt</code>, <code>Linie</code>, <code>Polygon</code> oder <code>Tabelle</code>) und legen Sie die <strong>Felder</strong> fest. Ausführlich beschrieben in [Layer bearbeiten](./layer_editing).</div>
</div>

  </TabItem>
  <TabItem value="My datasets" label="Meine Datensätze" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Durchsuchen Sie Ihre Bereiche nach dem gewünschten Datensatz.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Wählen Sie einen oder mehrere aus und klicken Sie auf <code>Layer hinzufügen</code> (<code>3 Layer hinzufügen</code>, wenn Sie drei ausgewählt haben).</div>
</div>

  </TabItem>
  <TabItem value="Catalog" label="Katalog" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Durchsuchen und filtern Sie den [Katalog](../workspace/catalog) nach dem passenden Datensatz. Es stehen dieselben Filter wie auf der Katalog-Seite zur Verfügung.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Wählen Sie einen oder mehrere Datensätze aus und klicken Sie auf <code>Layer hinzufügen</code>. GOAT bereitet eine Kopie für Ihr Projekt vor; der Layer zeigt währenddessen <code>Daten werden vorbereitet …</code>.</div>
</div>

  </TabItem>
  <TabItem value="External" label="Daten verbinden" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Wählen Sie links eine gespeicherte Verbindung unter <code>Angeheftet</code> oder <code>Zuletzt verwendet</code>, öffnen Sie <code>Alle Verbindungen</code> oder klicken Sie auf <code>Neue Verbindung</code>, um einen Dienst über seine Adresse zu verbinden. Darunter wählen Sie unter <code>Von GOAT bereitgestellt</code> <code>OpenStreetMap</code> bzw. <code>Overture Maps</code>, um deren Features für ein Gebiet hinzuzufügen, <code>Straßennetz</code>, um das Routing-Netz von GOAT auf ein Gebiet zuzuschneiden, oder <code>ÖPNV-Netz</code>, um das ÖPNV-Netz von GOAT auf ein Gebiet zuzuschneiden.</div>
</div>

<Tabs>
  <TabItem value="Connections" label="Verbindungen" default className="tabItemBox">

Eine [Verbindung](../data/connections.md) merkt sich die Adresse eines WMS-, WMTS-, WFS-, XYZ-Kachel- oder COG-Dienstes und, falls er eine verlangt, seine Anmeldung. So fügen Sie und alle, mit denen Sie sie teilen, seine Layer hinzu, ohne die Adresse erneut einzugeben.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Öffnen Sie eine Verbindung. Um eine anzulegen, klicken Sie auf <code>Neue Verbindung</code>, fügen die Adresse unter <code>Link einfügen</code> ein, klicken auf <code>Erkennen</code>, wählen eine <code>Anmeldung</code>, falls der Dienst eine verlangt, und klicken auf <code>Verbinden</code>. [Verbindung anlegen](../data/connections.md#create) erklärt jedes Feld.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Haken Sie die gewünschten Layer an. Die Vorschau zeigt den Layer, den Sie anklicken.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Klicken Sie auf die Schaltfläche, die nennt, wie viele Layer Sie angehakt haben, zum Beispiel <code>3 Layer hinzufügen</code>.</div>
</div>

Was Sie von jeder Art von Dienst erwarten können:

<Tabs>
  <TabItem value="WFS" label="WFS" default className="tabItemBox">
    <div class="step">
      <div class="content"><p>Ein WFS wird über seinen <strong>GetCapabilities</strong>-Link eingebunden. Seine Features werden als neuer Datensatz <strong>in GOAT kopiert</strong>, den Sie gestalten, filtern und analysieren können.</p>Betreibt ein WMS-Server unter derselben Adresse auch einen WFS, lässt Sie das Formular zwischen <code>Live anzeigen (WMS)</code> und <code>Features importieren (WFS)</code> wählen.</div>
    </div>
  </TabItem>

  <TabItem value="WMS" label="WMS" className="tabItemBox">
    <div class="step">
      <div class="content"><p>Ein WMS wird über seinen <strong>GetCapabilities</strong>-Link eingebunden.</p>Hier können Sie mehrere Layer auswählen, GOAT <strong>zeichnet sie jedoch als einen</strong>.</div>
    </div>
  </TabItem>

  <TabItem value="WMTS" label="WMTS" className="tabItemBox">
    <div class="step">
      <div class="content"><p>Ein WMTS lässt sich über eine <strong>direkte URL</strong> oder einen <strong>GetCapabilities</strong>-Link einbinden.</p>Die Projektion muss <strong>Web Mercator (EPSG:3857)</strong> und GoogleMaps-kompatibel sein. Andernfalls unterscheiden sich die Zoomstufen, und die Quelle lässt sich nicht hinzufügen.</div>
    </div>
  </TabItem>

  <TabItem value="XYZ" label="XYZ" className="tabItemBox">
    <div class="step">
      <div class="content"><p>Ein <strong>XYZ-Kacheln</strong>-Layer ist jede Kachel-URL mit <code>&#123;z&#125;/&#123;x&#125;/&#123;y&#125;</code>-Platzhaltern. Zählt ein Dienst seine Kachelzeilen von Süden (TMS), schreiben Sie <code>&#123;-y&#125;</code> statt <code>&#123;y&#125;</code>; <code>&#123;s&#125;</code> verteilt die Anfragen auf die Subdomains a, b und c, <code>&#123;switch:1,2,3&#125;</code> auf die genannten (höchstens 16). Layer, die über GOAT angezeigt werden, laden jede Kachel von der ersten dieser Subdomains; Layer, die Ihr Browser lädt, verteilen ihre Anfragen auf alle. Die Adresse ist der Layer, es gibt also keine Layerliste zur Auswahl; prüfen Sie, ob die Vorschau zeigt, was Sie erwarten.</p></div>
    </div>
  </TabItem>

  <TabItem value="COG" label="COG" className="tabItemBox">
    <div class="step">
      <div class="content"><p>Ein <strong>Cloud Optimized GeoTIFF (COG)</strong> wird über einen direkten <code>.tif</code>/<code>.tiff</code>-Link eingebunden. Die Datei wird stückweise direkt von ihrem Speicherort gelesen, es wird nichts zu GOAT hochgeladen. Ein COG hat keine Anmeldung.</p></div>
    </div>
  </TabItem>
</Tabs>

  </TabItem>

  <TabItem value="OpenData" label="OpenStreetMap / Overture Maps" className="tabItemBox">

GOAT hält eine Kopie von [OpenStreetMap](https://www.openstreetmap.org) und [Overture Maps](https://overturemaps.org) vor und kopiert die gewählten Features in einen neuen Layer, den Sie anschließend gestalten, filtern und analysieren können. Der Layer ist eine Momentaufnahme: Spätere Änderungen an der Quelle erscheinen darin nicht.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Wählen Sie, was Sie hinzufügen möchten. Bei OpenStreetMap sind das <code>Punkte</code>, <code>Linien</code> oder <code>Polygone</code>, bei Overture Maps eines der Themen, etwa <code>Orte</code>, <code>Gebäude</code> oder <code>Verwaltungsgebiete</code>. Ein Layer hat eine Geometrie; enthält ein Thema mehrere, wählen Sie eine unter <code>Geometrietyp</code>.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content"><p>Legen Sie das <code>Gebiet</code> fest. Es beginnt als <code>Kartenausschnitt</code>: Verschieben und zoomen Sie die Karte, bis der gestrichelte Rahmen das Gebiet zeigt. Unter <code>Zum Gebiet hinzufügen</code> wählen Sie stattdessen <code>Regionen</code> aus einer durchsuchbaren Liste, <code>Polygon zeichnen</code> auf der Karte (Eckpunkte anklicken, mit Doppelklick abschließen) oder setzen <code>Punkt und Umkreis</code> (Mittelpunkt anklicken, dann den Umkreis darunter einstellen; über sein Stiftsymbol lassen sich Mittelpunkt und Rand auf der Karte ziehen). Regionen, Polygone und Kreise lassen sich zu einem Gebiet kombinieren; der Kartenausschnitt ersetzt sie, und sie ersetzen den Kartenausschnitt. Einen Teil entfernen Sie mit dem Kreuz in seiner Zeile; <code>Abbrechen</code> oder die Esc-Taste beendet das Zeichnen.</p>Hinzugefügt wird jedes Feature, das das Gebiet berührt, auch eines, das über seine Grenze hinausreicht.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content"><p>Um nur einen Teil der Features hinzuzufügen, klicken Sie unter <code>Tag-Filter</code> (OpenStreetMap) bzw. <code>Attributfilter</code> (Overture Maps) auf <code>Filter hinzufügen</code>. Wählen Sie ein <code>Tag</code> bzw. <code>Attribut</code> und einen oder mehrere <code>Werte</code>; ohne Werte bleibt jedes Feature, das das Tag hat. Die Listen zeigen, was im Gebiet vorkommt, und, sobald gezählt, wie viele Features. Bei mehreren Filtern wählen Sie, ob Features <code>alle</code> oder <code>eine</code> der Bedingungen erfüllen müssen. Die Info-Schaltfläche neben einem Filter öffnet die Bedeutung des Tags im OpenStreetMap-Wiki bzw. die Dokumentation von Overture Maps.</p>Für eine Bedingung, die der Baukasten nicht abbildet, wechseln Sie zu <code>SQL</code> und schreiben sie selbst, zum Beispiel <code>tags['amenity'] IN ('school', 'kindergarten')</code>.</div>
</div>

<div class="step">
  <div class="step-number">7</div>
  <div class="content">Prüfen Sie den <code>Layername</code> und den Ort unter <code>Speichern in</code> und klicken Sie auf <code>Layer hinzufügen</code>. Der Layer erscheint, sobald der Job fertig ist.</div>
</div>

:::info

Ein Layer umfasst bis zu 1.000.000 Features. Liegen im Gebiet mehr oder ist es zu groß zum Lesen, fordert GOAT Sie auf, <code>Werte für einen Filter oder ein kleineres Gebiet</code> zu wählen. Werte können sogar ein ganzes Land passend machen, etwa <code>shop</code> = <code>supermarket</code> für alle Supermärkte in Deutschland oder <code>category</code> = <code>grocery_store</code> bei Overture Maps. <code>Layer hinzufügen</code> wartet, während GOAT die Größe des Gebiets prüft.

:::

Die Lizenz der Daten steht oben im Bereich: OpenStreetMap steht unter der ODbL, Overture Maps unter der ODbL, Orte unter CDLA-Permissive 2.0. Nennen Sie die Quelle, wenn Sie damit erstellte Karten weitergeben.

  </TabItem>
  <TabItem value="StreetNetwork" label="Straßennetz" className="tabItemBox">

<code>Straßennetz</code> schneidet das Netz, auf dem GOAT routet, auf ein Gebiet zu und speichert es als Straßennetz-[Datenpaket](../data/dataset_types#datensätze-aus-mehreren-layern) mit Kanten und Knoten. Jede Straße, die das Gebiet berührt, bleibt vollständig und mit ihrer Steigung erhalten, sodass Routing-Werkzeuge das Datenpaket wie jedes andere Straßennetz auswählen und bergauf und bergab wie auf dem GOAT-Netz routen. Wählen Sie das Gebiet wie bei OpenStreetMap, geben Sie unter <code>Name des Datenpakets</code> einen Namen ein und klicken Sie auf <code>Layer hinzufügen</code>. Das Datenpaket wird hinzugefügt, sobald seine Kanten und Knoten da sind; sein Routing-Graph wird danach erstellt, und Routing-Werkzeuge nutzen es, sobald sein Status <code>Bereit</code> lautet. Das Gebiet darf bis etwa 1.000 km² groß sein; bei einem größeren zeigt der Bereich an, dass es zu groß ist.

  </TabItem>
  <TabItem value="PublicTransportNetwork" label="ÖPNV-Netz" className="tabItemBox">

<code>ÖPNV-Netz</code> schneidet das ÖPNV-Netz von GOAT auf ein Gebiet zu und speichert es als [GTFS](https://www.plan4better.de/de/glossar/gtfs)-ÖPNV-Netz-[Datenpaket](../data/dataset_types#datensätze-aus-mehreren-layern). Jede Linie, die eine Haltestelle im Gebiet bedient, bleibt vollständig erhalten, mit allen ihren Fahrten und jeder Haltestelle, die diese anfahren, auch außerhalb des Gebiets, sodass eine Fahrt weiterhin von ihrer ersten bis zu ihrer letzten Haltestelle verläuft. Eine Haltestelle zählt mit ihrer Station: ein Steig knapp außerhalb des Gebiets gehört dazu, wenn seine Station darin liegt. Wählen Sie das Gebiet wie bei OpenStreetMap. Unter <code>Verkehrsmittel</code> wählen Sie die Verkehrsmittel, deren Linien erhalten bleiben; <code>Fernverkehrslinien ausschließen</code>, standardmäßig eingeschaltet, lässt Hochgeschwindigkeits- und InterCity-Züge, Nachtzüge, Fernbusse und lange Fährverbindungen weg, erkannt daran, wie weit ihre Fahrten reichen und wie weit ihre Halte auseinanderliegen. Geben Sie unter <code>Name des Datenpakets</code> einen Namen ein und klicken Sie auf <code>Layer hinzufügen</code>. Das Datenpaket wird hinzugefügt, sobald seine Layer da sind. Sein Fahrplan und seine Verknüpfung mit dem Standard-Straßennetz von GOAT werden danach erstellt, was einige Minuten dauert: Bis dahin lautet sein Status <code>Wird aktualisiert</code>, und sobald er <code>Bereit</code> lautet, ist das Datenpaket wie ein hochgeladener Feed für ÖPNV-Einzugsgebiete und Heatmaps nutzbar. Schlägt die Erstellung fehl, lautet der Status <code>Aktualisierung fehlgeschlagen</code>, und <code>Datenpaket aktualisieren</code> erstellt es erneut. Das Gebiet darf bis etwa 1.000 km² groß sein; bei einem größeren zeigt der Bereich an, dass es zu groß ist. Da Linien vollständig erhalten bleiben, wird auch ein Gebiet abgelehnt, das von sehr vielen Linien bedient wird, etwa mehrere Teile um große Bahnhöfe.

  </TabItem>
</Tabs>

  </TabItem>
</Tabs>

:::tip Tipp

Sie können alle Ihre Datensätze auf der [Inhalt-Seite](../workspace/content) verwalten. 

:::

### Layer-Reihenfolge

Bei der Visualisierung mehrerer Datensätze gleichzeitig ist die Layer-Reihenfolge entscheidend für die Erstellung klarer, lesbarer Karten. Daher <strong>kann die Layer-Reihenfolge interaktiv geändert werden</strong>.

Klicken Sie auf den Layer in der Layer-Liste und <strong>ziehen Sie ihn per Drag-and-drop</strong> an die gewünschte Position.


### Layer anzeigen / ausblenden

Klicken Sie auf das <img src={require('/img/icons/eye.png').default} alt="Layer anzeigen in GOAT" style={{ maxHeight: "flex", maxWidth: "flex", objectFit: "cover"}}/> Symbol neben dem Layer-Namen, um einen Layer vorübergehend aus der Kartenansicht <strong>auszublenden</strong>. Ein erneuter Klick auf das Auge macht den Layer <strong>wieder sichtbar</strong>.

### Layer gruppieren

Klicken Sie auf die <img src={require('/img/icons/layer.png').default} alt="Layer gruppieren" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> <code>Gruppe erstellen</code> Schaltfläche oben im Layer Panel, um **Layer-Gruppen zu erstellen**, die dabei helfen, verwandte Datensätze zusammen zu organisieren.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie auf die <code>Gruppe erstellen</code> Schaltfläche <img src={require('/img/icons/layer.png').default} alt="Layer gruppieren" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> oben im Layer Panel.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Geben Sie einen <strong>Namen für Ihre Layer-Gruppe</strong> in das erscheinende Dialogfeld ein.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Klicken Sie auf <code>Erstellen</code>, um <strong>die neue Layer-Gruppe zu erstellen</strong>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content"><strong>Ziehen Sie Layer</strong> aus der Haupt-Layer-Liste in Ihre neu erstellte Gruppe, um sie zu organisieren.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Verwenden Sie den <strong>Aufklappen/Zuklappen-Pfeil</strong> neben dem Gruppennamen, um den Gruppeninhalt anzuzeigen oder zu verbergen.</div>
</div>

### Optionen

Durch Klicken auf das <code>Weitere Optionen</code> <img src={require('/img/icons/3dots.png').default} alt="Optionen" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> Symbol haben Sie weitere Optionen zur <strong>Verwaltung und Organisation</strong> des ausgewählten Layers.

<div style={{ display: 'flex', justifyContent: 'center' }}>
<img src={require('/img/map/layers/layer_options_de.webp').default} alt="Layer-Optionen" style={{ maxHeight: "auto", maxWidth: "420px", objectFit: "cover", alignItems: 'center'}}/>
</div>

<p></p>

:::tip Tipp

Möchten Sie das Design Ihrer Layer ändern? Siehe [Layer-Styling](../category/style).  
Möchten Sie nur Teile Ihres Datensatzes visualisieren? Siehe [Filter](./filter). 

:::

### Features bearbeiten

Verwenden Sie <code>Features bearbeiten</code> aus dem <code>Weitere Optionen</code>-Menü des Layers, um Feature-Daten direkt auf der Karte zu aktualisieren.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie auf <code>Features bearbeiten</code> in den Layer-Optionen, um den <strong>Bearbeitungsmodus zu starten</strong>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie auf ein Feature auf der Karte, um dessen <strong>Attribute</strong> im rechten Panel zu öffnen.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Aktualisieren Sie die gewünschten Werte im Panel <code>Feature-Attribute</code>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Klicken Sie auf <code>Fertig</code>, um die Feature-Bearbeitung zu bestätigen.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Klicken Sie auf <code>Speichern</code>, um alle ausstehenden Änderungen zu übernehmen, oder auf <code>Verwerfen</code>, um sie zu verwerfen.</div>
</div>
