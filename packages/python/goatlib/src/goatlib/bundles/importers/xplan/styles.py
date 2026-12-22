"""How each XPlan class is drawn: the colours and line types of the PlanZV
(Planzeichenverordnung), the symbols a printed German plan uses.

The PlanZV annex (https://www.gesetze-im-internet.de/planzv_90/anlage.html)
names a colour per item, not a colour code ("Rot mittel", "Goldocker"); the
values here are GOAT's reading of those names. It covers land-use plans (BP, FP);
regional and landscape plans (RP, LP) have no national sign set, so their classes
take the sign of the same subject, as § 2 (2) PlanZV lets a plan derive signs.

GOAT Style documents keyed by class (a role `<Class>:<geometry>` uses its class's
entry). Building areas are coloured by their decoded use
(`artDerBaulNutzungWert`), the way a plan colours residential areas
red, mixed ones brown, commercial ones grey.
"""

from typing import Any

from goatlib.style.ids import assign_ids
from goatlib.tools.style import CLASS_OUTLINE, styled

BUILDING_LIMIT_BLUE = "#1f4fd1"
#: PlanZV 6.1 Straßenverkehrsflächen: Goldocker.
ROAD_OCHRE = "#e3b448"
GREEN = "#8cc63f"
#: PlanZV 13 (nature, planting): Grün dunkel.
FOREST_GREEN = "#3f8f3f"
#: PlanZV 12.2 Flächen für Wald: Blaugrün.
FOREST_BLUE_GREEN = "#2e8b7a"
WATER_BLUE = "#7fb8e6"
#: PlanZV 10.2 Wasserwirtschaft: Blau dunkel.
WATER_BLUE_DARK = "#1f5fa8"
#: PlanZV 4.1 Flächen für den Gemeinbedarf: Karminrot mittel.
PUBLIC_USE_CARMINE = "#c8325a"
#: PlanZV 15.11 and 15.13: Grau dunkel.
BOUNDARY_GREY = "#333333"
RED = "#d7191c"
#: PlanZV 5.2.1 Bahnanlagen: Violett mittel; 5.4 Luftverkehr: Violett dunkel.
VIOLET = "#9b59b6"
VIOLET_DARK = "#6a3d9a"
#: PlanZV 7 Versorgungsflächen and 15.1: Gelb hell.
YELLOW_LIGHT = "#f2e14c"
#: PlanZV 12.1 Flächen für die Landwirtschaft: Gelbgrün.
YELLOW_GREEN = "#c5d94a"

#: Colour of each kind of building area, by its decoded name: PlanZV 1.1
#: Wohnbauflächen Rot mittel, 1.2 gemischte Bauflächen Braun mittel, 1.3
#: gewerbliche Bauflächen Grau mittel, 1.4 Sonderbauflächen Orange mittel.
LAND_USE_COLORS: dict[str, str] = {
    "Kleinsiedlungsgebiet": "#f08080",
    "Reines Wohngebiet": "#e05050",
    "Allg Wohngebiet": "#e86f5f",
    "Besonderes Wohngebiet": "#d9573f",
    "Dorfgebiet": "#c99a6b",
    # A mixed area in the PlanZV (1.2.2, Braun mittel), not a residential one.
    "Doerfliches Wohngebiet": "#c99a6b",
    "Mischgebiet": "#b48250",
    "Urbanes Gebiet": "#a0703c",
    "Kerngebiet": "#8c5a32",
    "Gewerbegebiet": "#a6a6a6",
    "Industriegebiet": "#7f7f7f",
    "Sondergebiet Erholung": "#f5a623",
    "Sondergebiet Sonst": "#f5a623",
    "Wochenendhausgebiet": "#f5a623",
    "Sondergebiet": "#f5a623",
    "Sonstiges Gebiet": "#cccccc",
    # The general use, for plans that state only it, in its family's colour.
    "Wohn Bauflaeche": "#e86f5f",
    "Gemischte Bauflaeche": "#b48250",
    "Gewerbliche Bauflaeche": "#a6a6a6",
    "Sonder Bauflaeche": "#f5a623",
    "Sonstige Bauflaeche": "#cccccc",
}

#: A class without a look of its own: drawn, but never over the rest of the plan.
UNSTYLED_GREY = "#8c8c8c"


def _fill(color: str) -> tuple[str, dict[str, Any]]:
    return "polygon", {"fill": {"color": color, "opacity": 0.7}, "outline": False}


def _outline(color: str, dash: str = "solid") -> tuple[str, dict[str, Any]]:
    return "polygon", {
        "fill": False,
        "outline": {"color": color, "width": 2, "dash": dash},
    }


def _line(color: str, dash: str = "solid") -> tuple[str, dict[str, Any]]:
    return "line", {"line": {"color": color, "width": 2, "dash": dash}}


#: Building areas: one fill class per kind of use.
_LAND_USE = (
    "polygon",
    {
        # An area without a known kind of use (a municipality's own code)
        # belongs to no class below: the grey of an unstyled class.
        "fill": {"color": UNSTYLED_GREY, "opacity": 0.7},
        "outline": False,
        # The plan's zoning label, built at import (`beschriftung`).
        "label": {
            "text": "{beschriftung}",
            "placement": "inside",
            "size": 11,
            "color": "#222222",
            "halo": {"color": "#ffffff", "width": 1},
        },
    },
    {
        "field": "artDerBaulNutzungWert",
        "method": "categories",
        # Kinds sharing a colour (the special areas) are one class.
        "classes": [
            {
                "values": [n for n, c in LAND_USE_COLORS.items() if c == color],
                "fill": {"color": color},
            }
            for color in dict.fromkeys(LAND_USE_COLORS.values())
        ],
    },
)

#: Each sign and the classes drawn with it, by subject.
_SIGN_CLASSES: tuple[tuple[tuple, str], ...] = (
    # The plans themselves, and the parts of one.
    (_outline(BOUNDARY_GREY, "dashed"), "BP_Plan FP_Plan LP_Plan RP_Plan SO_Plan"),
    (
        _outline(BOUNDARY_GREY, "dotted"),
        "BP_Bereich FP_Bereich LP_Bereich RP_Bereich SO_Bereich "
        "LP_Abgrenzung RP_Planungsraum",
    ),
    (
        _line(BOUNDARY_GREY, "dotted"),
        "BP_NutzungsartenGrenze BP_RichtungssektorGrenze RP_Grenze SO_Grenze",
    ),
    # PlanZV 1: building areas; those of regional plans by analogy.
    (_LAND_USE, "BP_BaugebietsTeilFlaeche FP_BebauungsFlaeche"),
    (
        _fill(LAND_USE_COLORS["Wohn Bauflaeche"]),
        "RP_Siedlung RP_WohnenSiedlung RP_SonstigerSiedlungsbereich",
    ),
    (_fill(LAND_USE_COLORS["Gewerbliche Bauflaeche"]), "RP_IndustrieGewerbe"),
    (_fill(LAND_USE_COLORS["Sonder Bauflaeche"]), "RP_Einzelhandel"),
    (
        _outline(LAND_USE_COLORS["Kerngebiet"]),
        "BP_ZentralerVersorgungsbereich FP_ZentralerVersorgungsbereich",
    ),
    (_outline(RED), "RP_ZentralerOrt"),
    (_line(BOUNDARY_GREY), "RP_Achse"),
    (
        _outline(BOUNDARY_GREY),
        "RP_Raumkategorie RP_Funktionszuweisung RP_Sperrgebiet",
    ),
    # PlanZV 3: building lines and limits.
    (_outline(BUILDING_LIMIT_BLUE), "BP_UeberbaubareGrundstuecksFlaeche"),
    (_line(BUILDING_LIMIT_BLUE, "dashed"), "BP_BauGrenze"),
    (_line(RED), "BP_BauLinie"),
    # PlanZV 4: public use, sport and play.
    (
        _fill(PUBLIC_USE_CARMINE),
        "BP_GemeinbedarfsFlaeche FP_Gemeinbedarf BP_SpielSportanlagenFlaeche "
        "FP_SpielSportanlage RP_Sportanlage RP_SozialeInfrastruktur",
    ),
    # PlanZV 5 and 6: traffic; 6.4 and 5.3 name no colour. From XPlanGML 6
    # roads, water and water management are shared (SO) classes.
    (
        _fill(ROAD_OCHRE),
        "BP_StrassenVerkehrsFlaeche FP_Strassenverkehr SO_Strassenverkehr "
        "SO_Strassenverkehrsrecht RP_Strassenverkehr RP_Verkehr RP_SonstVerkehr",
    ),
    (_fill("#efd48c"), "BP_VerkehrsflaecheBesondererZweckbestimmung"),
    (_line("#2e8b57"), "BP_StrassenbegrenzungsLinie"),
    (_fill(VIOLET), "SO_Schienenverkehrsrecht RP_Schienenverkehr"),
    (_outline(VIOLET_DARK), "SO_Luftverkehrsrecht RP_Luftverkehr"),
    (_fill(WATER_BLUE), "RP_Wasserverkehr"),
    (
        _line(BOUNDARY_GREY, "dotted"),
        "RP_RadwegWanderweg BP_BereichOhneEinAusfahrtLinie",
    ),
    (_line(BOUNDARY_GREY), "BP_EinfahrtPunkt BP_EinfahrtsbereichLinie"),
    (_outline(BOUNDARY_GREY), "BP_Strassenkoerper"),
    # PlanZV 7: supply, disposal and measures against climate change.
    (
        _fill(YELLOW_LIGHT),
        "BP_VerEntsorgung FP_VerEntsorgung RP_Energieversorgung RP_Entsorgung "
        "RP_SonstigeInfrastruktur "
        "FP_AnpassungKlimawandel BP_NatuerlicherKlimaschutz "
        "FP_NatuerlicherKlimaschutz",
    ),
    (_outline(YELLOW_LIGHT), "FP_KeineZentrAbwasserBeseitigungFlaeche"),
    # The states' regional plan signs outline wind energy areas in black.
    (_outline(BOUNDARY_GREY), "RP_Kommunikation RP_ErneuerbareEnergie"),
    # PlanZV 9: Grün mittel. In a regional plan these lie over other uses.
    (_fill(GREEN), "BP_GruenFlaeche FP_Gruen LP_AllgGruenflaeche"),
    (
        _outline(GREEN),
        "LP_ErholungFreizeit RP_Erholung RP_Freiraum RP_GruenzugGruenzaesur "
        "RP_SonstigerFreiraumschutz RP_Klimaschutz",
    ),
    # PlanZV 10: water; 10.2 and 10.3 Blau dunkel.
    (
        _fill(WATER_BLUE),
        "BP_GewaesserFlaeche FP_Gewaesser SO_Gewaesser RP_Gewaesser",
    ),
    (
        _outline(WATER_BLUE_DARK),
        "BP_WasserwirtschaftsFlaeche FP_Wasserwirtschaft SO_Wasserwirtschaft "
        "RP_Wasserwirtschaft RP_Hochwasserschutz RP_Wasserschutz "
        "SO_SchutzgebietWasserrecht SO_Wasserrecht "
        "LP_WasserrechtGemeingebrEinschraenkungNaturschutz "
        "LP_WasserrechtSchutzgebiet LP_WasserrechtSonstige "
        "LP_WasserrechtWirtschaftAbflussHochwSchutz",
    ),
    # PlanZV 11 names no colour; 15.11 (mining): Grau dunkel.
    (
        _outline(BOUNDARY_GREY),
        "BP_AbgrabungsFlaeche BP_AufschuettungsFlaeche BP_BodenschaetzeFlaeche "
        "BP_RekultivierungsFlaeche FP_Abgrabung FP_Aufschuettung "
        "FP_Bodenschaetze RP_Rohstoff",
    ),
    # PlanZV 12: farming and forest.
    (
        _fill(YELLOW_GREEN),
        "BP_LandwirtschaftsFlaeche FP_LandwirtschaftsFlaeche BP_Landwirtschaft "
        "FP_Landwirtschaft RP_Landwirtschaft",
    ),
    (_outline(YELLOW_GREEN), "BP_KleintierhaltungFlaeche"),
    (_fill(FOREST_BLUE_GREEN), "BP_WaldFlaeche FP_WaldFlaeche RP_Forstwirtschaft"),
    (_outline(FOREST_BLUE_GREEN), "LP_Forstrecht SO_Forstrecht"),
    # PlanZV 13: nature and landscape, Grün dunkel.
    (
        _outline(FOREST_GREEN),
        "BP_AnpflanzungBindungErhaltung BP_AusgleichsFlaeche "
        "BP_AusgleichsMassnahme BP_EingriffsBereich "
        "BP_SchutzPflegeEntwicklungsFlaeche BP_SchutzPflegeEntwicklungsMassnahme "
        "FP_AusgleichsFlaeche FP_SchutzPflegeEntwicklung "
        "LP_AnpflanzungBindungErhaltung LP_Ausgleich "
        "LP_BiotopverbundBiotopvernetzung LP_Biotopverbundflaeche "
        "LP_Eingriffsregelung LP_Landschaftsbild LP_NutzungsAusschluss "
        "LP_NutzungserfordernisRegelung "
        "LP_SchutzBestimmterTeileVonNaturUndLandschaft LP_SchutzPflegeEntwicklung "
        "LP_SchutzobjektInternatRecht LP_ZieleErfordernisseMassnahmen "
        "LP_ZuBegruenendeGrundstueckflaeche LP_Zwischennutzung "
        "RP_NaturLandschaft RP_NaturschutzrechtlichesSchutzgebiet "
        "SO_SchutzgebietNaturschutzrecht",
    ),
    # PlanZV 14.1, 14.2 (heritage) and 15.3: Rot.
    (
        _outline(RED),
        "BP_ErhaltungsBereichFlaeche SO_Denkmalschutzrecht RP_Kulturlandschaft "
        "BP_NebenanlagenFlaeche BP_GemeinschaftsanlagenFlaeche",
    ),
    # PlanZV 15.4 to 15.12 and a building area's measures: black and white signs.
    (
        _outline(BOUNDARY_GREY),
        "BP_KennzeichnungsFlaeche FP_Kennzeichnung BP_AbstandsFlaeche "
        "BP_BesondererNutzungszweckFlaeche BP_FoerderungsFlaeche BP_FreiFlaeche "
        "BP_GebaeudeFlaeche BP_Immissionsschutz BP_NebenanlagenAusschlussFlaeche "
        "BP_NichtUeberbaubareGrundstuecksflaeche BP_PersGruppenBestimmteFlaeche "
        "BP_RegelungVergnuegungsstaetten BP_Sichtflaeche BP_SpezielleBauweise "
        "BP_TechnischeMassnahmenFlaeche BP_Veraenderungssperre "
        "BP_WohngebaeudeFlaeche BP_ZusatzkontingentLaerm "
        "BP_ZusatzkontingentLaermFlaeche FP_Nutzungsbeschraenkung "
        "FP_NutzungsbeschraenkungsFlaeche FP_PrivilegiertesVorhaben "
        "FP_VorbehalteFlaeche LP_Bodenschutzrecht LP_SonstigesRecht "
        "RP_Bodenschutz RP_LaermschutzBauschutz SO_Bodenschutzrecht SO_Gebiet "
        "SO_SchutzgebietSonstigesRecht SO_Sichtflaeche SO_SonstigesRecht",
    ),
    (
        _outline(BOUNDARY_GREY, "dashed"),
        "BP_Wegerecht SO_Baubeschraenkung SO_Bauverbotszone",
    ),
    (
        _line(BOUNDARY_GREY),
        "BP_AbstandsMass BP_FirstRichtungsLinie BP_GebaeudeStellung "
        "BP_HoehenFestsetzung BP_HoehenMass BP_ImmissionsortLaerm",
    ),
)

#: Class to (the geometry its look is for, the symbol parts[, the classification]).
XPLAN_CLASS_STYLES: dict[str, tuple] = {
    name: sign for sign, names in _SIGN_CLASSES for name in names.split()
}


def _parts(role_class: str, geometry: str | None) -> dict[str, Any] | None:
    """The class's symbol for this geometry. A class drawn as another geometry
    (a tree of a planting area, a road's axis) keeps the sign's colour and dash."""
    entry = XPLAN_CLASS_STYLES.get(role_class)
    if entry is None:
        return None
    if entry[0] == geometry:
        return entry[1]
    sign = next(part for part in entry[1].values() if part)
    color, dash = sign["color"], sign.get("dash", "solid")
    if geometry == "line":
        # PlanZV 8 names no colour for supply lines, and light yellow is
        # hardly visible as a line.
        if color == YELLOW_LIGHT:
            color = BOUNDARY_GREY
        return _line(color, dash)[1]
    if geometry == "polygon":
        return _outline(color, dash)[1]
    if geometry == "point":
        return {"marker": {"color": color, "size": 6}, "outline": dict(CLASS_OUTLINE)}
    return None


def _unstyled(geometry: str | None, seed: str | None) -> dict[str, Any] | None:
    """A thin grey outline, line or dot: a random colour, which is what any
    other upload gets, would cover the plan's other layers."""
    parts = {
        "polygon": {"fill": False, "outline": {"color": UNSTYLED_GREY, "width": 1}},
        "line": {"line": {"color": UNSTYLED_GREY, "width": 1}},
        "point": {"marker": {"color": UNSTYLED_GREY, "size": 5}},
    }.get(geometry or "")
    return assign_ids(styled(geometry, parts, seed=seed)) if parts else None


def xplan_role_style(
    role: str, geometry: str | None, *, seed: str | None = None
) -> dict[str, Any] | None:
    """The style of a member layer of this role: its class's PlanZV look for the
    layer's geometry, else the grey of a class without one."""
    role_class = role.split(":", 1)[0]
    parts = _parts(role_class, geometry)
    if parts is None:
        return _unstyled(geometry, seed)
    doc = styled(geometry, parts, seed=seed)
    entry = XPLAN_CLASS_STYLES[role_class]
    if len(entry) > 2 and entry[0] == geometry:
        doc["classify"] = [entry[2]]
    return assign_ids(doc)
