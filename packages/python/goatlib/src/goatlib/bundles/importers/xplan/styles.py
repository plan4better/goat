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

#: Class to (the geometry its look is for, the symbol parts[, the classification]).
XPLAN_CLASS_STYLES: dict[str, tuple] = {
    "BP_Plan": _outline(BOUNDARY_GREY, "dashed"),
    "FP_Plan": _outline(BOUNDARY_GREY, "dashed"),
    "BP_Bereich": _outline(BOUNDARY_GREY, "dotted"),
    "FP_Bereich": _outline(BOUNDARY_GREY, "dotted"),
    "BP_BaugebietsTeilFlaeche": _LAND_USE,
    "FP_BebauungsFlaeche": _LAND_USE,
    "BP_UeberbaubareGrundstuecksFlaeche": _outline(BUILDING_LIMIT_BLUE),
    "BP_BauGrenze": _line(BUILDING_LIMIT_BLUE, "dashed"),
    "BP_BauLinie": _line(RED),
    "BP_NutzungsartenGrenze": _line(BOUNDARY_GREY, "dotted"),
    "BP_StrassenbegrenzungsLinie": _line("#2e8b57"),
    "BP_StrassenVerkehrsFlaeche": _fill(ROAD_OCHRE),
    "FP_Strassenverkehr": _fill(ROAD_OCHRE),
    # From XPlanGML 6 roads, water and water management are shared classes.
    "SO_Strassenverkehr": _fill(ROAD_OCHRE),
    "SO_Gewaesser": _fill(WATER_BLUE),
    "SO_Wasserwirtschaft": _outline(WATER_BLUE_DARK),
    "BP_VerkehrsflaecheBesondererZweckbestimmung": _fill("#efd48c"),
    "BP_GruenFlaeche": _fill(GREEN),
    "FP_Gruen": _fill(GREEN),
    "BP_WaldFlaeche": _fill(FOREST_BLUE_GREEN),
    "FP_WaldFlaeche": _fill(FOREST_BLUE_GREEN),
    "BP_GewaesserFlaeche": _fill(WATER_BLUE),
    "BP_WasserwirtschaftsFlaeche": _outline(WATER_BLUE_DARK),
    "FP_Wasserwirtschaft": _outline(WATER_BLUE_DARK),
    "FP_Gewaesser": _fill(WATER_BLUE),
    "BP_GemeinbedarfsFlaeche": _fill(PUBLIC_USE_CARMINE),
    "FP_Gemeinbedarf": _fill(PUBLIC_USE_CARMINE),
    "BP_KennzeichnungsFlaeche": _outline(BOUNDARY_GREY),
    "FP_Kennzeichnung": _outline(BOUNDARY_GREY),
    "BP_AnpflanzungBindungErhaltung": _outline(FOREST_GREEN),
    "SO_Schienenverkehrsrecht": _fill(VIOLET),
    "SO_Luftverkehrsrecht": _outline(VIOLET_DARK),
    "BP_VerEntsorgung": _fill(YELLOW_LIGHT),
    "FP_VerEntsorgung": _fill(YELLOW_LIGHT),
    "BP_LandwirtschaftsFlaeche": _fill(YELLOW_GREEN),
    "FP_LandwirtschaftsFlaeche": _fill(YELLOW_GREEN),
    # PlanZV 13.1 and 13.3: Grün dunkel.
    "BP_SchutzPflegeEntwicklungsFlaeche": _outline(FOREST_GREEN),
    "FP_SchutzPflegeEntwicklung": _outline(FOREST_GREEN),
    "SO_SchutzgebietNaturschutzrecht": _outline(FOREST_GREEN),
    # PlanZV 14.1, 14.2 and 15.3: Rot.
    "BP_ErhaltungsBereichFlaeche": _outline(RED),
    "SO_Denkmalschutzrecht": _outline(RED),
    "BP_NebenanlagenFlaeche": _outline(RED),
    "BP_GemeinschaftsanlagenFlaeche": _outline(RED),
    "FP_KeineZentrAbwasserBeseitigungFlaeche": _outline(YELLOW_LIGHT),
    # The plans themselves, and the parts of one.
    "LP_Plan": _outline(BOUNDARY_GREY, "dashed"),
    "RP_Plan": _outline(BOUNDARY_GREY, "dashed"),
    "SO_Plan": _outline(BOUNDARY_GREY, "dashed"),
    "LP_Bereich": _outline(BOUNDARY_GREY, "dotted"),
    "RP_Bereich": _outline(BOUNDARY_GREY, "dotted"),
    "SO_Bereich": _outline(BOUNDARY_GREY, "dotted"),
    "LP_Abgrenzung": _outline(BOUNDARY_GREY, "dotted"),
    "RP_Planungsraum": _outline(BOUNDARY_GREY, "dotted"),
    "RP_Grenze": _line(BOUNDARY_GREY, "dotted"),
    "SO_Grenze": _line(BOUNDARY_GREY, "dotted"),
    "BP_RichtungssektorGrenze": _line(BOUNDARY_GREY, "dotted"),
    # PlanZV 1: building areas, by analogy.
    "RP_Siedlung": _fill(LAND_USE_COLORS["Wohn Bauflaeche"]),
    "RP_WohnenSiedlung": _fill(LAND_USE_COLORS["Wohn Bauflaeche"]),
    "RP_SonstigerSiedlungsbereich": _fill(LAND_USE_COLORS["Wohn Bauflaeche"]),
    "RP_IndustrieGewerbe": _fill(LAND_USE_COLORS["Gewerbliche Bauflaeche"]),
    "RP_Einzelhandel": _fill(LAND_USE_COLORS["Sonder Bauflaeche"]),
    "BP_ZentralerVersorgungsbereich": _outline(LAND_USE_COLORS["Kerngebiet"]),
    "FP_ZentralerVersorgungsbereich": _outline(LAND_USE_COLORS["Kerngebiet"]),
    "RP_ZentralerOrt": _outline(RED),
    "RP_Achse": _line(BOUNDARY_GREY),
    "RP_Raumkategorie": _outline(BOUNDARY_GREY),
    "RP_Funktionszuweisung": _outline(BOUNDARY_GREY),
    "RP_Sperrgebiet": _outline(BOUNDARY_GREY),
    # PlanZV 4: public use, sport and play.
    "BP_SpielSportanlagenFlaeche": _fill(PUBLIC_USE_CARMINE),
    "FP_SpielSportanlage": _fill(PUBLIC_USE_CARMINE),
    "RP_Sportanlage": _fill(PUBLIC_USE_CARMINE),
    "RP_SozialeInfrastruktur": _fill(PUBLIC_USE_CARMINE),
    # PlanZV 5 and 6: traffic; 6.4 and 5.3 name no colour.
    "RP_Strassenverkehr": _fill(ROAD_OCHRE),
    "RP_Verkehr": _fill(ROAD_OCHRE),
    "RP_SonstVerkehr": _fill(ROAD_OCHRE),
    "SO_Strassenverkehrsrecht": _fill(ROAD_OCHRE),
    "RP_Schienenverkehr": _fill(VIOLET),
    "RP_Luftverkehr": _outline(VIOLET_DARK),
    "RP_Wasserverkehr": _fill(WATER_BLUE),
    "RP_RadwegWanderweg": _line(BOUNDARY_GREY, "dotted"),
    "BP_EinfahrtPunkt": _line(BOUNDARY_GREY),
    "BP_EinfahrtsbereichLinie": _line(BOUNDARY_GREY),
    "BP_BereichOhneEinAusfahrtLinie": _line(BOUNDARY_GREY, "dotted"),
    "BP_Strassenkoerper": _outline(BOUNDARY_GREY),
    # PlanZV 7: supply, disposal and measures against climate change.
    "RP_Energieversorgung": _fill(YELLOW_LIGHT),
    "RP_Entsorgung": _fill(YELLOW_LIGHT),
    "RP_ErneuerbareEnergie": _fill(YELLOW_LIGHT),
    "RP_Klimaschutz": _fill(YELLOW_LIGHT),
    "RP_SonstigeInfrastruktur": _fill(YELLOW_LIGHT),
    "FP_AnpassungKlimawandel": _fill(YELLOW_LIGHT),
    "BP_NatuerlicherKlimaschutz": _fill(YELLOW_LIGHT),
    "FP_NatuerlicherKlimaschutz": _fill(YELLOW_LIGHT),
    "RP_Kommunikation": _outline(BOUNDARY_GREY),
    # PlanZV 9: Grün mittel. In a regional plan these lie over other uses.
    "LP_AllgGruenflaeche": _fill(GREEN),
    "LP_ErholungFreizeit": _outline(GREEN),
    "RP_Erholung": _outline(GREEN),
    "RP_Freiraum": _outline(GREEN),
    "RP_GruenzugGruenzaesur": _outline(GREEN),
    "RP_SonstigerFreiraumschutz": _outline(GREEN),
    # PlanZV 10: water; 10.2 and 10.3 Blau dunkel.
    "RP_Gewaesser": _fill(WATER_BLUE),
    "RP_Hochwasserschutz": _outline(WATER_BLUE_DARK),
    "RP_Wasserschutz": _outline(WATER_BLUE_DARK),
    "RP_Wasserwirtschaft": _outline(WATER_BLUE_DARK),
    "SO_SchutzgebietWasserrecht": _outline(WATER_BLUE_DARK),
    "SO_Wasserrecht": _outline(WATER_BLUE_DARK),
    "LP_WasserrechtGemeingebrEinschraenkungNaturschutz": _outline(WATER_BLUE_DARK),
    "LP_WasserrechtSchutzgebiet": _outline(WATER_BLUE_DARK),
    "LP_WasserrechtSonstige": _outline(WATER_BLUE_DARK),
    "LP_WasserrechtWirtschaftAbflussHochwSchutz": _outline(WATER_BLUE_DARK),
    # PlanZV 11 names no colour; 15.11 (mining): Grau dunkel.
    "BP_AbgrabungsFlaeche": _outline(BOUNDARY_GREY),
    "BP_AufschuettungsFlaeche": _outline(BOUNDARY_GREY),
    "BP_BodenschaetzeFlaeche": _outline(BOUNDARY_GREY),
    "BP_RekultivierungsFlaeche": _outline(BOUNDARY_GREY),
    "FP_Abgrabung": _outline(BOUNDARY_GREY),
    "FP_Aufschuettung": _outline(BOUNDARY_GREY),
    "FP_Bodenschaetze": _outline(BOUNDARY_GREY),
    "RP_Rohstoff": _outline(BOUNDARY_GREY),
    # PlanZV 12: farming and forest.
    "BP_Landwirtschaft": _fill(YELLOW_GREEN),
    "FP_Landwirtschaft": _fill(YELLOW_GREEN),
    "RP_Landwirtschaft": _fill(YELLOW_GREEN),
    "BP_KleintierhaltungFlaeche": _outline(YELLOW_GREEN),
    "RP_Forstwirtschaft": _fill(FOREST_BLUE_GREEN),
    "LP_Forstrecht": _outline(FOREST_BLUE_GREEN),
    "SO_Forstrecht": _outline(FOREST_BLUE_GREEN),
    # PlanZV 13: nature and landscape, Grün dunkel.
    "BP_AusgleichsFlaeche": _outline(FOREST_GREEN),
    "BP_AusgleichsMassnahme": _outline(FOREST_GREEN),
    "BP_EingriffsBereich": _outline(FOREST_GREEN),
    "BP_SchutzPflegeEntwicklungsMassnahme": _outline(FOREST_GREEN),
    "FP_AusgleichsFlaeche": _outline(FOREST_GREEN),
    "LP_AnpflanzungBindungErhaltung": _outline(FOREST_GREEN),
    "LP_Ausgleich": _outline(FOREST_GREEN),
    "LP_BiotopverbundBiotopvernetzung": _outline(FOREST_GREEN),
    "LP_Biotopverbundflaeche": _outline(FOREST_GREEN),
    "LP_Eingriffsregelung": _outline(FOREST_GREEN),
    "LP_Landschaftsbild": _outline(FOREST_GREEN),
    "LP_NutzungsAusschluss": _outline(FOREST_GREEN),
    "LP_NutzungserfordernisRegelung": _outline(FOREST_GREEN),
    "LP_SchutzBestimmterTeileVonNaturUndLandschaft": _outline(FOREST_GREEN),
    "LP_SchutzPflegeEntwicklung": _outline(FOREST_GREEN),
    "LP_SchutzobjektInternatRecht": _outline(FOREST_GREEN),
    "LP_ZieleErfordernisseMassnahmen": _outline(FOREST_GREEN),
    "LP_ZuBegruenendeGrundstueckflaeche": _outline(FOREST_GREEN),
    "LP_Zwischennutzung": _outline(FOREST_GREEN),
    "RP_NaturLandschaft": _outline(FOREST_GREEN),
    "RP_NaturschutzrechtlichesSchutzgebiet": _outline(FOREST_GREEN),
    # PlanZV 14: heritage, Rot.
    "RP_Kulturlandschaft": _outline(RED),
    # PlanZV 15.4 to 15.12 and a building area's measures: black and white signs.
    "BP_AbstandsFlaeche": _outline(BOUNDARY_GREY),
    "BP_BesondererNutzungszweckFlaeche": _outline(BOUNDARY_GREY),
    "BP_FoerderungsFlaeche": _outline(BOUNDARY_GREY),
    "BP_FreiFlaeche": _outline(BOUNDARY_GREY),
    "BP_GebaeudeFlaeche": _outline(BOUNDARY_GREY),
    "BP_Immissionsschutz": _outline(BOUNDARY_GREY),
    "BP_NebenanlagenAusschlussFlaeche": _outline(BOUNDARY_GREY),
    "BP_NichtUeberbaubareGrundstuecksflaeche": _outline(BOUNDARY_GREY),
    "BP_PersGruppenBestimmteFlaeche": _outline(BOUNDARY_GREY),
    "BP_RegelungVergnuegungsstaetten": _outline(BOUNDARY_GREY),
    "BP_Sichtflaeche": _outline(BOUNDARY_GREY),
    "BP_SpezielleBauweise": _outline(BOUNDARY_GREY),
    "BP_TechnischeMassnahmenFlaeche": _outline(BOUNDARY_GREY),
    "BP_Veraenderungssperre": _outline(BOUNDARY_GREY),
    "BP_WohngebaeudeFlaeche": _outline(BOUNDARY_GREY),
    "BP_ZusatzkontingentLaerm": _outline(BOUNDARY_GREY),
    "BP_ZusatzkontingentLaermFlaeche": _outline(BOUNDARY_GREY),
    "FP_Nutzungsbeschraenkung": _outline(BOUNDARY_GREY),
    "FP_NutzungsbeschraenkungsFlaeche": _outline(BOUNDARY_GREY),
    "FP_PrivilegiertesVorhaben": _outline(BOUNDARY_GREY),
    "FP_VorbehalteFlaeche": _outline(BOUNDARY_GREY),
    "LP_Bodenschutzrecht": _outline(BOUNDARY_GREY),
    "RP_Bodenschutz": _outline(BOUNDARY_GREY),
    "RP_LaermschutzBauschutz": _outline(BOUNDARY_GREY),
    "SO_Bodenschutzrecht": _outline(BOUNDARY_GREY),
    "SO_Gebiet": _outline(BOUNDARY_GREY),
    "SO_SchutzgebietSonstigesRecht": _outline(BOUNDARY_GREY),
    "SO_Sichtflaeche": _outline(BOUNDARY_GREY),
    "SO_SonstigesRecht": _outline(BOUNDARY_GREY),
    "LP_SonstigesRecht": _outline(BOUNDARY_GREY),
    "BP_Wegerecht": _outline(BOUNDARY_GREY, "dashed"),
    "SO_Baubeschraenkung": _outline(BOUNDARY_GREY, "dashed"),
    "SO_Bauverbotszone": _outline(BOUNDARY_GREY, "dashed"),
    "BP_AbstandsMass": _line(BOUNDARY_GREY),
    "BP_FirstRichtungsLinie": _line(BOUNDARY_GREY),
    "BP_GebaeudeStellung": _line(BOUNDARY_GREY),
    "BP_HoehenFestsetzung": _line(BOUNDARY_GREY),
    "BP_HoehenMass": _line(BOUNDARY_GREY),
    "BP_ImmissionsortLaerm": _line(BOUNDARY_GREY),
}

#: PlanZV 8, main supply lines, names no colour: a line of these classes is not
#: drawn in the light yellow of their areas.
SUPPLY_LINE_CLASSES = {
    "BP_VerEntsorgung",
    "FP_VerEntsorgung",
    "RP_Energieversorgung",
    "RP_Entsorgung",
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
        if role_class in SUPPLY_LINE_CLASSES:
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
