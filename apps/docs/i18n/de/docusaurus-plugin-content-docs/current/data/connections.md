---
sidebar_position: 4
sidebar_label: Verbindungen
description: "Gespeicherte Verbindungen zu WMS-, WMTS-, XYZ-, COG- und WFS-Diensten: anlegen, mit Anmeldung versehen, ihre Layer hinzufügen, teilen, in veröffentlichten Projekten zeigen sowie löschen oder wiederherstellen."
---

# Verbindungen

Eine **Verbindung** ist ein gespeicherter Zugang zu einem externen Dienst: einem **WMS**, einem **WMTS**, einer Vorlage für **XYZ-Kacheln**, einem **Cloud Optimized GeoTIFF (COG)** oder einem **WFS**. GOAT merkt sich seine Adresse und, falls der Dienst eine verlangt, seine Anmeldung. So können Sie und alle, mit denen Sie die Verbindung teilen, ihre Layer jedem Projekt hinzufügen, ohne die Adresse erneut einzugeben.

- **Live** (WMS, WMTS, XYZ-Kacheln, COG): Die Layer werden bei jedem Laden der Karte vom Dienst gezeichnet. Nichts wird in GOAT kopiert.
- **Kopie** (WFS): Die Features werden als Datensatz in GOAT importiert, den Sie wie einen hochgeladenen gestalten, filtern und analysieren können.

Verbindungen sind Inhalte wie Datensätze und Projekte: Jede liegt in einem Bereich, erscheint auf der [Inhalt-Seite](../workspace/content.md) unter dem Typ <code>Verbindungen</code> und lässt sich teilen, umbenennen und löschen.

## Wo Sie sie finden {#rail}

Verbindungen legen Sie im Dialog zum Verbinden von Daten an und öffnen sie dort: Klicken Sie in einem Projekt auf <code>+ Layer hinzufügen</code> und wählen Sie <code>Daten verbinden</code> (siehe [Layer](../map/layers.md)). Die Liste links darin zeigt:

- <code>Angeheftet</code>: die Verbindungen, die Sie angeheftet haben (erst, wenn Sie eine angeheftet haben).
- <code>Zuletzt verwendet</code>: die drei Verbindungen, die Sie zuletzt genutzt haben.
- <code>Alle Verbindungen</code>: jede Verbindung, die Sie öffnen können, mit ihrer Anzahl.
- <code>Neue Verbindung</code>: einen Dienst verbinden, den Sie noch nicht gespeichert haben.
- <code>Von GOAT bereitgestellt</code>: OpenStreetMap, Overture Maps und die Netze von GOAT, beschrieben auf der Seite [Layer](../map/layers.md).

Eine geteilte Verbindung, auch Ihre eigene, zeigt ein Personen-Symbol; sein Tooltip nennt, mit wem sie geteilt ist, zum Beispiel <code>Geteilt mit Team A</code>.

Eine Verbindung, die nicht Ihnen gehört, nennt unter ihrem Namen ihren Eigentümer: die Person, der sie gehört, oder das Team oder die Organisation, in deren Bereich sie liegt, zum Beispiel <code>Eigentum von Ana Roth · maps.example.org</code>.

## Verbindung anlegen {#create}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Klicken Sie in der Liste links auf <code>Neue Verbindung</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Fügen Sie unter <code>Link einfügen</code> die Adresse des Dienstes ein und klicken Sie auf <code>Erkennen</code>: einen GetCapabilities-Link eines WMS, WMTS oder WFS, eine Kachel-Vorlage mit Platzhaltern für z, x und y oder den Link zu einer <code>.tif</code>-Datei. GOAT erkennt den Typ am Link. Oder wählen Sie den Typ aus den Kacheln darunter, unter <code>Webdienste</code>: WMS, WMTS, WFS, XYZ-Kacheln oder COG. Kacheln mit <code>Bald</code> sowie die Gruppen <code>Datenbanken</code>, <code>Cloud-Speicher</code> und <code>Dateien und Tabellen</code> lassen sich noch nicht wählen.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Prüfen Sie die <code>Adresse des Dienstes</code>. Die Zeile darunter nennt, was GOAT gefunden hat, zum Beispiel <code>Erkannt: WMS 1.3.0 · 12 Layer</code>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Viele Kartenserver betreiben unter derselben Adresse wie ihren WMS auch einen WFS. Dann sagt das Formular das, zum Beispiel <code>Derselbe Server bietet auch einen WFS an (WFS 2.0.0, 4 Feature-Typen).</code>, und Sie wählen <code>Live anzeigen (WMS)</code>, um seine Karten zu zeichnen, oder <code>Features importieren (WFS)</code>, um seine Features in GOAT zu kopieren.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Geben Sie der Verbindung einen Namen und wählen Sie, falls der Dienst eine verlangt, eine <code>Anmeldung</code> (siehe [Anmeldung](#sign-in)).</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Klicken Sie auf <code>Verbinden</code>. GOAT liest den Dienst, speichert die Verbindung und öffnet sie mit ihren Layern.</div>
</div>

Die Zeile unter dem Namen nennt, wo die Verbindung liegt, zum Beispiel <code>Gespeichert in Meine Inhalte.</code> In einem Team- oder Organisationsbereich ergänzt sie <code>Mitglieder können sie nutzen. Passwort oder Schlüssel bleiben verborgen.</code> Eine in einem Projekt angelegte Verbindung kommt in den Bereich des Projekts, eine auf der Inhalt-Seite angelegte in den Bereich, der dort gezeigt wird.

Liegt in einem Ihrer Bereiche bereits eine Verbindung mit derselben Adresse und demselben Typ, sagt das Formular <code>Diese Verbindung haben Sie bereits</code> und bietet <code>Öffnen</code> an. Hat eine andere Person eine Verbindung zu dieser Adresse mit Ihnen geteilt, sagt es <code>Eine Verbindung zu dieser Adresse wurde bereits mit Ihnen geteilt</code> und bietet ebenfalls <code>Öffnen</code> an. Ihre eigene können Sie in beiden Fällen trotzdem anlegen, zum Beispiel für ein anderes Konto.

Kann GOAT sich nicht verbinden, behält das Formular Ihre Eingaben und sagt, was passiert ist, zum Beispiel <code>Der Dienst ist nicht erreichbar.</code>, <code>Der Dienst hat die Anmeldung abgelehnt</code>, <code>Diese Adresse ist kein WMS-Dienst.</code>, <code>GOAT liest dieses Dokument nicht.</code> oder <code>GOAT kann diese Adresse nicht erreichen.</code> Hat der Dienst einen eigenen Fehlertext geschickt, folgt er als <code>Der Dienst hat geantwortet: …</code>

### Von Ihrem Browser oder über GOAT angezeigt {#delivery}

- **Ohne Anmeldung** lädt Ihr Browser die Karten direkt vom Dienst, wie bei jeder Webkarte (ein COG ist die Ausnahme, siehe unten). Deshalb funktioniert auch ein Dienst, den nur Ihr eigenes Netz erreicht, etwa ein WMS in Ihrem Intranet: Ihr Browser lädt ihn und liest für GOAT auch seine Layerliste.
- **Manche Dienste erlauben Web-Apps nicht, sie zu laden.** GOAT zeigt sie dann über den eigenen Server, und das Formular sagt <code>Über GOAT angezeigt, weil der Dienst keinen direkten Zugriff aus Browsern erlaubt</code>. Kann Ihre GOAT-Installation auch das nicht, sagt das Formular <code>Dieser Dienst erlaubt keinen direkten Zugriff aus Browsern, und dieser Server kann ihn nicht über GOAT leiten.</code>
- **Mit Anmeldung** wird eine Verbindung immer über GOAT angezeigt, damit Passwort oder Schlüssel nie einen Browser erreichen.
- **Ein COG** wird wie jeder COG-Layer von GOAT gezeichnet: Der Server von GOAT liest die Datei stückweise an ihrem Speicherort und sendet die Kartenkacheln. Beim Verbinden muss auch Ihr Browser die Datei laden können; ein COG, den Ihr Browser nicht laden kann, lässt sich noch nicht verbinden.
- **Ein WFS** wird vom Server von GOAT kopiert und muss daher von dort erreichbar sein.

Über GOAT angezeigte Layer zählen wie Ihre eigenen Layer als Traffic. Layer, die Ihr Browser direkt vom Dienst lädt, zählen nicht.

## Anmeldung {#sign-in}

Wählen Sie unter <code>Anmeldung</code>:

- <code>Keine</code>: Der Dienst verlangt keine Anmeldung.
- <code>Benutzer und Passwort</code>: Geben Sie <code>Benutzer</code> und <code>Passwort</code> ein.
- <code>API-Schlüssel</code>: Geben Sie den <code>Schlüssel</code> ein. Unter <code>Weitere Optionen</code> legt <code>Senden als</code> fest, ob GOAT ihn als <code>Abfrageparameter</code> oder als <code>Header</code> sendet, und <code>Name</code> ist der Name dieses Parameters oder Headers (<code>apikey</code>, sofern Sie ihn nicht ändern).

Gut zu wissen:

- Eine Anmeldung braucht eine https-Adresse: Bei einfachem http sagt das Formular <code>Für eine Anmeldung braucht es eine https-Adresse.</code> Ihre Administration kann einfaches http für Dienste in Ihrem eigenen Netz erlauben.
- Ein COG hat keine Anmeldung.
- Passwort oder Schlüssel werden verschlüsselt gespeichert, und niemand kann sie wieder auslesen, auch Sie nicht. Wenn Sie die Verbindung bearbeiten, zeigt das Feld <code>Passwort gespeichert</code> oder <code>Schlüssel endet auf 1234</code>.
- Ein Dienst, dessen Kacheln von einem anderen Server als seiner Adresse kommen, lässt sich nicht mit Anmeldung zeigen: <code>Die Kacheln kommen von einem anderen Server, daher kann GOAT sie nicht mit der Anmeldung zeigen.</code>
- Gibt es keine Anmeldung zur Auswahl und sagt das Formular <code>Für die Anmeldung braucht dieser Server einen Schlüssel zum Verschlüsseln</code>, hat Ihre GOAT-Installation noch keinen Schlüssel, mit dem sie Anmeldungen verschlüsseln kann. Verbindungen ohne Anmeldung funktionieren. Wenden Sie sich an Ihre Administration; selbst betriebene Installationen setzen ihn wie in der [Konfigurationsreferenz](../self_hosting/docker_compose/configuration.md#connections) beschrieben.

### Ein Schlüssel in der Adresse {#key-in-address}

Manche Adressen enthalten einen Schlüssel als Parameter, zum Beispiel `https://tiles.example.com/{z}/{x}/{y}.png?apikey=abc123`. GOAT behält eine solche Adresse so, wie Sie sie eingegeben haben, und zeigt: <code>Diese Adresse enthält einen Schlüssel. Alle, die den Layer sehen, können ihn lesen. Damit er verborgen bleibt, wählen Sie unter Anmeldung API-Schlüssel.</code>

Die Adresse samt Schlüssel ist für alle sichtbar, die ihre Layer sehen, im Projekt und auf einer veröffentlichten Karte. Damit der Schlüssel verborgen bleibt, entfernen Sie ihn aus der Adresse und geben ihn stattdessen unter <code>Anmeldung</code> als <code>API-Schlüssel</code> ein. GOAT verschiebt ihn nicht von selbst: Die Browser-Schlüssel kommerzieller Grundkarten sind dafür gedacht, öffentlich zu sein, sind an die Website gebunden, die sie sendet, und funktionieren über GOAT oft nicht.

## Layer hinzufügen {#add-layers}

Eine geöffnete Verbindung zeigt ihren Namen, ein Abzeichen <code>Live</code> oder <code>Kopie</code> und eine Zeile mit Typ, Host und dem Zeitpunkt, zu dem GOAT den Dienst zuletzt geprüft hat, etwa <code>WMS · maps.example.org · geprüft vor 2 Stunden</code>. Darunter stehen die Layer des Dienstes, mit Suche, Kontrollkästchen und einer Vorschau des Layers, den Sie anklicken.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Haken Sie die gewünschten Layer an. Bei einem WMS können Sie mehrere anhaken; GOAT zeichnet sie als einen Layer.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Klicken Sie auf die Schaltfläche unten, die nennt, wie viele Layer Sie angehakt haben, zum Beispiel <code>3 Layer hinzufügen</code>.</div>
</div>

Die Zeile neben der Schaltfläche sagt, wie die Layer angezeigt werden: <code>Live vom Server angezeigt. Nichts wird in GOAT kopiert.</code>, <code>Live über GOAT angezeigt. Die Anmeldung bleibt auf dem Server.</code> oder bei einem WFS <code>Als Kopie in GOAT importiert.</code>

GOAT behält die Layerliste, sobald es sie gelesen hat, sodass die Verbindung ohne Warten öffnet. <code>Layerliste aktualisieren</code> im Menü der Verbindung liest sie erneut, zum Beispiel wenn der Anbieter Layer ergänzt hat.

## Alle Verbindungen {#all-connections}

<code>Alle Verbindungen</code> listet jede Verbindung, die Sie öffnen können, mit Name und Host (und ihrem Eigentümer, wenn sie nicht Ihnen gehört), <code>Typ</code>, <code>Geteilt mit</code>, <code>Status</code> und <code>Zuletzt verwendet</code>. Der Status ist <code>Funktioniert</code>, <code>Nicht erreichbar</code>, <code>Anmeldung nötig</code> oder <code>Unbekannt</code>.

- Suchen Sie mit <code>Nach Name, Typ oder Adresse suchen</code> und filtern Sie mit <code>Alle</code>, <code>Meine</code> oder <code>Mit mir geteilt</code>.
- Eine Zeile über der Tabelle zählt die fehlerhaften, zum Beispiel <code>2 Verbindungen funktionieren nicht</code>.
- Heften Sie eine Verbindung an, damit sie oben in der Liste links unter <code>Angeheftet</code> steht.
- Das Menü einer Zeile bietet <code>Umbenennen</code>, <code>Teilen</code>, <code>Adresse und Anmeldung bearbeiten</code> und <code>Löschen</code>, soweit Ihre Rolle es erlaubt.

Eine Verbindung, die seit einiger Zeit nicht funktioniert, sagt das beim Öffnen, zum Beispiel <code>Seit 3 Tagen nicht erreichbar.</code>, gefolgt von der Antwort des Dienstes und davon, in wie vielen Projekten ihre Layer eine Meldung zur fehlenden Quelle zeigen, mit einer Schaltfläche <code>Adresse bearbeiten</code>.

## Adresse und Anmeldung bearbeiten {#edit}

Bearbeiter öffnen <code>Adresse und Anmeldung bearbeiten</code> im Menü der Verbindung. Es ist das Formular, mit dem die Verbindung angelegt wurde:

- Lassen Sie das Feld für Passwort oder Schlüssel leer, um den gespeicherten Wert zu behalten.
- Liegt die neue Adresse auf einem anderen Host, muss die Anmeldung neu eingegeben werden: <code>Für einen neuen Host muss die Anmeldung neu eingegeben werden.</code> Die gespeicherte Anmeldung geht nie an einen anderen Server.
- Beim Speichern liest GOAT den Dienst unter der neuen Adresse und aktualisiert jeden Layer, der aus der Verbindung gezeichnet wird. Ein Layer, dessen Teil des Dienstes verschwunden ist, zeigt <code>Vom Dienst nicht mehr angeboten</code>.

## Verbindung teilen {#share}

Eine Verbindung teilen Sie wie einen Datensatz: <code>Teilen</code> in ihrem Menü öffnet den Dialog zum Teilen mit den Tabs <code>Personen</code> und <code>Teams</code>; einen öffentlichen Tab hat eine Verbindung nicht. Der Dialog sagt: <code>Personen mit Zugriff können ihre Layer hinzufügen. Bearbeiter können Adresse und Anmeldung ändern. Niemand kann das Passwort oder den Schlüssel sehen.</code>

| Rolle | Was sie erlaubt |
|---|---|
| <code>Betrachter</code> | Die Verbindung öffnen, ihre Layer durchsehen und sie Projekten hinzufügen, die Sie bearbeiten dürfen. |
| <code>Bearbeiter</code> | Zusätzlich umbenennen, Adresse und Anmeldung ändern, teilen und <code>Darf in veröffentlichten Projekten gezeigt werden</code> setzen. |
| <code>Eigentümer</code> | Zusätzlich löschen und aus dem Papierkorb wiederherstellen. In <code>Meine Inhalte</code> sind das Sie, in einem Team- oder Organisationsbereich der Eigentümer des Bereichs oder ein Admin. |

Ein gespeichertes Passwort oder einen Schlüssel sieht niemand, und unterhalb von Bearbeiter auch den Benutzernamen nicht. In einem Team- oder Organisationsbereich können die Mitglieder eine Verbindung nutzen wie die Datensätze des Bereichs; markieren Sie sie als <code>Eingeschränkt</code>, um sie auf die Personen zu beschränken, mit denen sie geteilt ist.

## Veröffentlichte Projekte {#published-projects}

- **Layer ohne Anmeldung, die Browser laden dürfen**, und COG-Layer erscheinen auf einer veröffentlichten Karte wie im Projekt.
- **Layer, die über GOAT angezeigt werden** (eine Verbindung mit Anmeldung oder ein Dienst, den Browser nicht laden dürfen), erscheinen auf einer veröffentlichten Karte nur, wenn ein Bearbeiter unter <code>Adresse und Anmeldung bearbeiten</code> die Option <code>Darf in veröffentlichten Projekten gezeigt werden</code> eingeschaltet hat: <code>Alle mit dem Link zu einem veröffentlichten Projekt sehen diese Karten. Die Anmeldung bleibt verborgen.</code> Die Anmeldung selbst wird nie gezeigt.

Ohne diese Option zeigen solche Layer auf der veröffentlichten Karte <code>Nicht für die öffentliche Nutzung freigegeben</code>, und der Tab „Öffentlich“ des Dialogs zum Teilen warnt vor dem Veröffentlichen, zum Beispiel <code>2 Layer stammen aus Verbindungen, die nicht für die öffentliche Nutzung freigegeben sind.</code> Innerhalb Ihrer Organisation sieht jeder, der einen solchen Layer sehen darf, ihn in jedem Fall. Schalten Sie die Option aus, dauert es bis zu 15 Minuten, bis bereits geöffnete Karten das merken.

Wie Sie ein Projekt veröffentlichen, steht unter [Öffentliches Teilen](../sharing/public.md).

## Wenn ein Layer nicht angezeigt werden kann {#layer-states}

Ein Layer aus einer Verbindung, der sich nicht zeichnen lässt, zeigt im Layer-Panel statt seiner Legende eine Zeile:

- <code>Quelle fehlt</code>: Seine Verbindung wurde gelöscht.
- <code>Anmeldung nötig</code>: Der Dienst hat die gespeicherte Anmeldung abgelehnt, oder die Verbindung kam mit einem importierten Projekt, und noch niemand hat ihre Anmeldung eingegeben.
- <code>Vom Dienst nicht mehr angeboten</code>: Der Dienst bietet den Teil, den dieser Layer zeigt, nicht mehr an.
- <code>Nicht für die öffentliche Nutzung freigegeben</code>: siehe [Veröffentlichte Projekte](#published-projects).

Wo Sie die Verbindung öffnen dürfen, bietet die Zeile <code>Verbindung öffnen</code> an.

## Verbindung löschen {#delete}

Nur der Eigentümer des Bereichs oder ein Admin kann eine Verbindung löschen (in <code>Meine Inhalte</code> sind das Sie). <code>Löschen</code> im Menü der Verbindung fragt nach, bevor gelöscht wird. Es nennt, wie viele Layer die Verbindung nutzen, zum Beispiel <code>3 Layer in 2 Projekten nutzen diese Verbindung. Sie werden nicht mehr geladen und zeigen eine Meldung zur fehlenden Quelle.</code>, und bei einer geteilten Verbindung, wer sie verliert, zum Beispiel <code>Team A kann sie dann nicht mehr nutzen.</code> Bestätigen Sie mit <code>Verbindung löschen</code>.

- Die Verbindung kommt in den [Papierkorb](../sharing/sharing.md#papierkorb) ihres Bereichs, wo sie 30 Tage lang wiederhergestellt werden kann; ihre Layer laden dann wieder.
- Ist sie endgültig entfernt, bleiben ihre Layer in ihren Projekten und zeigen <code>Quelle fehlt</code>, bis Sie sie entfernen.
- Aus einem WFS kopierte Layer behalten ihre Features, denn die Kopie liegt in GOAT; nur das Aktualisieren vom Dienst funktioniert nicht mehr.

:::info Layer, die vor den Verbindungen hinzugefügt wurden

Layer, die aus einem Dienst hinzugefügt wurden, bevor GOAT Verbindungen hatte, wurden automatisch mit Verbindungen verknüpft: eine pro Dienst, Bereich und Eigentümer, benannt nach Host und Typ, etwa <code>maps.example.org (WMS)</code>. Sie werden genau wie zuvor gezeichnet. Benennen Sie diese Verbindungen um, teilen oder bearbeiten Sie sie wie jede andere.

:::
