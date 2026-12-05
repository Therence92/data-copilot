"""Exports : Excel (graphique natif + formules), PowerPoint (graphique natif), PNG, CSV.

Les graphiques Excel et PowerPoint sont de VRAIS graphiques Office, modifiables
par le destinataire (pas des images collées).
"""
from __future__ import annotations

import io
import re
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.chart.data import CategoryChartData  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

from . import catalog  # noqa: E402

BLEU = "#1F4E79"
BLEU_RGB = RGBColor(0x1F, 0x4E, 0x79)
GRIS_RGB = RGBColor(0x59, 0x59, 0x59)
PALETTE_RGB = [BLEU_RGB, RGBColor(0xA6, 0xA6, 0xA6), RGBColor(0xC0, 0x00, 0x00),
               RGBColor(0x2E, 0x75, 0xB6), RGBColor(0xED, 0x7D, 0x31), RGBColor(0x70, 0xAD, 0x47)]

TYPES_XLSX = {"barres": ("column", None), "barres_horizontales": ("bar", None),
              "ligne": ("line", None), "camembert": ("pie", None)}
TYPES_PPTX = {"barres": XL_CHART_TYPE.COLUMN_CLUSTERED, "barres_horizontales": XL_CHART_TYPE.BAR_CLUSTERED,
              "ligne": XL_CHART_TYPE.LINE_MARKERS, "camembert": XL_CHART_TYPE.PIE}


def _format_colonne(nom: str) -> str:
    n = nom.lower()
    if re.search(r"taux|part|pct|atteinte|var|evol", n):
        return "pct"
    if re.search(r"\bca\b|^ca_|_ca$|marge|montant|objectif|cout|panier|prix|euro", n):
        return "euro"
    return "nombre"


def _format_monnaie() -> str:
    """Format Excel des montants, dans la devise de la source active."""
    d = catalog.devise()
    return "# ##0 €" if d == "€" else f'# ##0 "{d}"'


def _nombre(ws, i, j, x, fmt):
    """Écrit un nombre, ou une cellule vide si la valeur n'existe pas (ex. marge absente de la source)."""
    if x is None or pd.isna(x):
        ws.write_blank(i, j, None, fmt)
    else:
        ws.write_number(i, j, float(x), fmt)


def _pivot_si_couleur(df: pd.DataFrame, g: dict) -> pd.DataFrame:
    if g.get("couleur"):
        return df.pivot_table(index=g["x"], columns=g["couleur"], values=g["y"], aggfunc="sum").reset_index()
    return df


# ---------------------------------------------------------------------- Excel
def excel_reponse(question: str, df: pd.DataFrame, g: dict, sql: str, score_qualite: float | None = None,
                  reponse: str = "") -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as xw:
        wb = xw.book
        f_euro = wb.add_format({"num_format": _format_monnaie()})
        f_pct = wb.add_format({"num_format": "0.0%"})
        f_titre = wb.add_format({"bold": True, "font_size": 14, "font_color": BLEU})
        f_wrap = wb.add_format({"text_wrap": True, "valign": "top"})
        f_gras = wb.add_format({"bold": True})

        # Onglet Données : tableau Excel filtrable + ligne de total en formules
        df.to_excel(xw, sheet_name="Données", index=False, startrow=0)
        ws = xw.sheets["Données"]
        n, m = df.shape
        colonnes = []
        for j, col in enumerate(df.columns):
            kind = _format_colonne(col)
            num = pd.api.types.is_numeric_dtype(df[col])
            total = "sum" if num and kind != "pct" else ("average" if num else None)
            colonnes.append({"header": str(col), **({"total_function": total} if total else {})})
            ws.set_column(j, j, max(12, min(40, len(str(col)) + 4)),
                          f_euro if num and kind == "euro" else f_pct if num and kind == "pct" else None)
        if n:
            colonnes[0]["total_string"] = colonnes[0].get("total_string", "Total")
            colonnes[0].pop("total_function", None)
            ws.add_table(0, 0, n + 1, m - 1, {"columns": colonnes, "total_row": True, "style": "Table Style Medium 2"})

        # Onglet Graphique : graphique natif relié aux cellules de l'onglet Données
        if g.get("type") not in (None, "aucun") and n:
            gdf = _pivot_si_couleur(df, g)
            if g.get("couleur"):
                gdf.to_excel(xw, sheet_name="Données graphique", index=False)
                src, cols_y = "Données graphique", list(gdf.columns[1:])
                xcol, nrows = 0, len(gdf)
            else:
                src, cols_y = "Données", [g["y"]]
                xcol, nrows = list(df.columns).index(g["x"]), n
            kind, _ = TYPES_XLSX[g["type"]]
            chart = wb.add_chart({"type": kind})
            for c in cols_y:
                j = list(gdf.columns if g.get("couleur") else df.columns).index(c)
                chart.add_series({
                    "name": str(c),
                    "categories": [src, 1, xcol, nrows, xcol],
                    "values": [src, 1, j, nrows, j],
                    **({"fill": {"color": BLEU}, "line": {"color": BLEU}} if len(cols_y) == 1 and kind != "pie" else {}),
                    **({"data_labels": {"percentage": True}} if kind == "pie" else {}),
                })
            chart.set_title({"name": question[:90]})
            chart.set_legend({"position": "bottom"} if len(cols_y) > 1 or kind == "pie" else {"none": True})
            chart.set_size({"width": 900, "height": 480})
            wsg = wb.add_worksheet("Graphique")
            wsg.insert_chart("B2", chart)

        # Onglet Méthode : traçabilité
        wsm = wb.add_worksheet("Méthode")
        wsm.set_column(0, 0, 24)
        wsm.set_column(1, 1, 110, f_wrap)
        wsm.write(0, 0, "Data Copilot – export", f_titre)
        lignes = [("Question", question), ("Réponse", reponse), ("Requête SQL", sql),
                  ("Extraction", datetime.now().strftime("%d/%m/%Y %H:%M")),
                  ("Score qualité des données", f"{score_qualite}/100" if score_qualite is not None else "n.d."),
                  ("Lignes", str(n))]
        for i, (k, v) in enumerate(lignes, start=2):
            wsm.write(i, 0, k, f_gras)
            wsm.write(i, 1, v)
    return buf.getvalue()


def _v(a, b, delta=0.0):
    """Valeur pré-calculée d'une formule (affichée même si le tableur ne recalcule pas)."""
    try:
        return a / b + delta if b else ""
    except Exception:
        return ""


def excel_commentaire(c) -> bytes:
    """Tableau de bord mensuel : écarts calculés par FORMULES Excel (le fichier reste vivant)."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as xw:
        wb = xw.book
        f_euro = wb.add_format({"num_format": _format_monnaie()})
        f_pct = wb.add_format({"num_format": "+0.0%;-0.0%;0.0%"})
        f_pct2 = wb.add_format({"num_format": "0.0%"})
        f_h = wb.add_format({"bold": True, "bg_color": BLEU, "font_color": "white", "border": 1})
        f_titre = wb.add_format({"bold": True, "font_size": 14, "font_color": BLEU})
        f_wrap = wb.add_format({"text_wrap": True, "valign": "top"})

        def bloc(nom, df, dim, avec_obj):
            ws = wb.add_worksheet(nom)
            ws.write(0, 0, f"{nom} – {c.faits['periode']['libelle']}", f_titre)
            heads = [c.faits.get("axes", {}).get(dim) or {"region": "Région", "categorie": "Catégorie"}.get(dim, dim), "CA", "CA M-1", "CA N-1", "Var. M-1", "Var. N-1", "Marge", "Taux de marge"]
            if avec_obj:
                heads += ["Objectif", "Atteinte"]
            for j, h in enumerate(heads):
                ws.write(2, j, h, f_h)
            for i, r in enumerate(df.itertuples(index=False), start=3):
                x = i + 1  # numéro de ligne Excel
                ws.write(i, 0, getattr(r, dim))
                ws.write_number(i, 1, r.ca, f_euro)
                ws.write_number(i, 2, r.ca_m1, f_euro)
                ws.write_number(i, 3, r.ca_n1, f_euro)
                ws.write_formula(i, 4, f"=IFERROR(B{x}/C{x}-1,\"\")", f_pct, _v(r.ca, r.ca_m1, -1))
                ws.write_formula(i, 5, f"=IFERROR(B{x}/D{x}-1,\"\")", f_pct, _v(r.ca, r.ca_n1, -1))
                _nombre(ws, i, 6, r.marge, f_euro)
                ws.write_formula(i, 7, f"=IFERROR(G{x}/B{x},\"\")", f_pct2, _v(r.marge, r.ca))
                if avec_obj:
                    obj = 0 if pd.isna(r.objectif) else r.objectif
                    ws.write_number(i, 8, obj, f_euro)
                    ws.write_formula(i, 9, f"=IFERROR(B{x}/I{x},\"\")", f_pct2, _v(r.ca, obj))
            last = 3 + len(df)
            ws.write(last, 0, "Total", f_h)
            t = {k: float(df[k].fillna(0).sum()) for k in ["ca", "ca_m1", "ca_n1", "marge"] + (["objectif"] if avec_obj else [])}
            for j, col, k in [(1, "B", "ca"), (2, "C", "ca_m1"), (3, "D", "ca_n1"), (6, "G", "marge")] + (
                    [(8, "I", "objectif")] if avec_obj else []):
                ws.write_formula(last, j, f"=SUM({col}4:{col}{last})", f_euro, t[k])
            x = last + 1
            ws.write_formula(last, 4, f"=IFERROR(B{x}/C{x}-1,\"\")", f_pct, _v(t["ca"], t["ca_m1"], -1))
            ws.write_formula(last, 5, f"=IFERROR(B{x}/D{x}-1,\"\")", f_pct, _v(t["ca"], t["ca_n1"], -1))
            ws.write_formula(last, 7, f"=IFERROR(G{x}/B{x},\"\")", f_pct2, _v(t["marge"], t["ca"]))
            if avec_obj:
                ws.write_formula(last, 9, f"=IFERROR(B{x}/I{x},\"\")", f_pct2, _v(t["ca"], t["objectif"]))
            ws.set_column(0, 0, 18)
            ws.set_column(1, len(heads), 14)
            ws.conditional_format(3, 5, last - 1, 5, {"type": "3_color_scale", "min_color": "#F8696B",
                                                       "mid_color": "#FFFFFF", "max_color": "#63BE7B"})
            chart = wb.add_chart({"type": "column"})
            chart.add_series({"name": "CA", "categories": [nom, 3, 0, last - 1, 0], "values": [nom, 3, 1, last - 1, 1],
                              "fill": {"color": BLEU}})
            chart.add_series({"name": "CA N-1", "categories": [nom, 3, 0, last - 1, 0], "values": [nom, 3, 3, last - 1, 3],
                              "fill": {"color": "#A6A6A6"}})
            if avec_obj:
                line = wb.add_chart({"type": "line"})
                line.add_series({"name": "Objectif", "categories": [nom, 3, 0, last - 1, 0],
                                 "values": [nom, 3, 8, last - 1, 8], "line": {"color": "#C00000", "dash_type": "dash"},
                                 "marker": {"type": "diamond"}})
                chart.combine(line)
            chart.set_title({"name": f"CA par {heads[0].lower()}"})
            chart.set_legend({"position": "bottom"})
            chart.set_size({"width": 760, "height": 380})
            ws.insert_chart(last + 3, 0, chart)

        bloc("Régions", c.tableau_regions, "region", bool(c.tableau_regions["objectif"].notna().any()))
        bloc("Catégories", c.tableau_categories, "categorie", False)
        ws = wb.add_worksheet("Commentaire")
        ws.set_column(0, 0, 120, f_wrap)
        ws.write(0, 0, f"Commentaire CODIR – {c.faits['periode']['libelle']}", f_titre)
        ws.write(2, 0, c.texte)
        if c.chiffres_non_verifies:
            ws.write(4, 0, "⚠ Chiffres à vérifier : " + ", ".join(c.chiffres_non_verifies))
    return buf.getvalue()


# ----------------------------------------------------------------- PowerPoint
def _slide_titre(prs, titre: str, sous_titre: str = ""):
    s = prs.slides.add_slide(prs.slide_layouts[6])  # vierge
    tb = s.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(12.3), Inches(0.9)).text_frame
    tb.word_wrap = True
    p = tb.paragraphs[0]
    p.text = titre
    p.font.size, p.font.bold, p.font.color.rgb = Pt(26), True, BLEU_RGB
    if sous_titre:
        p2 = tb.add_paragraph()
        p2.text = sous_titre
        p2.font.size, p2.font.color.rgb = Pt(13), GRIS_RGB
    return s


def _ajouter_graphique(slide, df, g, x, y, w, h):
    gdf = _pivot_si_couleur(df, g)
    cd = CategoryChartData()
    cd.categories = [str(v) for v in gdf[g["x"]]]
    series = list(gdf.columns[1:]) if g.get("couleur") else [g["y"]]
    for s in series:
        cd.add_series(str(s), [None if pd.isna(v) else float(v) for v in gdf[s]])
    chart = slide.shapes.add_chart(TYPES_PPTX[g["type"]], x, y, w, h, cd).chart
    chart.has_title = False
    chart.font.size = Pt(12)
    chart.has_legend = len(series) > 1 or g["type"] == "camembert"
    if g["type"] != "camembert":
        chart.value_axis.tick_labels.number_format = '#,##0'
        chart.value_axis.tick_labels.number_format_is_linked = False
        chart.value_axis.major_gridlines.format.line.color.rgb = RGBColor(0xD9, 0xD9, 0xD9)
        for i, serie in enumerate(chart.plots[0].series):
            couleur = PALETTE_RGB[i % len(PALETTE_RGB)]
            if g["type"] == "ligne":
                serie.format.line.color.rgb = couleur
            else:
                serie.format.fill.solid()
                serie.format.fill.fore_color.rgb = couleur
    if chart.has_legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
    return chart


def _puces(slide, texte: str, x, y, w, h, taille=15):
    tf = slide.shapes.add_textbox(x, y, w, h).text_frame
    tf.word_wrap = True
    lignes = [l.strip(" -•*") for l in texte.splitlines() if l.strip(" -•*")]
    for i, l in enumerate(lignes):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = "• " + l.replace("**", "")
        p.font.size = Pt(taille)
        p.space_after = Pt(8)


def pptx_reponse(question: str, reponse: str, df: pd.DataFrame, g: dict, source: str = "") -> bytes:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    s = _slide_titre(prs, question, source)
    if g.get("type") not in (None, "aucun") and not df.empty:
        _ajouter_graphique(s, df, g, Inches(0.5), Inches(1.4), Inches(7.8), Inches(5.6))
        _puces(s, reponse.replace(". ", ".\n"), Inches(8.6), Inches(1.6), Inches(4.3), Inches(5.4), 14)
    else:
        _puces(s, reponse.replace(". ", ".\n"), Inches(0.5), Inches(1.6), Inches(12), Inches(5.4))
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def pptx_commentaire(c) -> bytes:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    gf = c.faits["global"]
    titre = f"Performance commerciale – {c.faits['periode']['libelle']}"
    morceaux = [f"CA {gf['ca_fmt']}" + (f" ({gf['var_n1_fmt']} vs N-1)" if gf["var_n1_fmt"] != "n.d." else "")]
    if gf["atteinte_objectif_fmt"] != "n.d.":
        morceaux.append(f"Atteinte objectif {gf['atteinte_objectif_fmt']}")
    if gf["taux_marge_fmt"] != "n.d.":
        morceaux.append(f"Taux de marge {gf['taux_marge_fmt']}")
    sous = " · ".join(morceaux)
    s = _slide_titre(prs, titre, sous)
    series = {"ca": "CA", "ca_n1": "CA N-1", "objectif": "Objectif"}
    if c.tableau_regions["objectif"].isna().all():   # source sans objectifs
        series.pop("objectif")
    reg = c.tableau_regions[["region", *series]].rename(columns=series)
    long = reg.melt(id_vars="region", var_name="serie", value_name="valeur")
    _ajouter_graphique(s, long, {"type": "barres", "x": "region", "y": "valeur", "couleur": "serie"},
                       Inches(0.5), Inches(1.5), Inches(7.4), Inches(5.6))
    _puces(s, c.texte, Inches(8.2), Inches(1.6), Inches(4.8), Inches(5.6), 13)

    s2 = _slide_titre(prs, "Détail par catégorie", c.faits["periode"]["libelle"])
    cat = (c.tableau_categories.nlargest(15, "ca")   # au-delà de 15 catégories, le graphique devient illisible
           [["categorie", "ca", "ca_n1"]].rename(columns={"ca": "CA", "ca_n1": "CA N-1"}))
    long = cat.melt(id_vars="categorie", var_name="serie", value_name="valeur")
    _ajouter_graphique(s2, long, {"type": "barres", "x": "categorie", "y": "valeur", "couleur": "serie"},
                       Inches(0.5), Inches(1.5), Inches(12.3), Inches(5.6))
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ PNG / CSV
def png(df: pd.DataFrame, g: dict, titre: str = "") -> bytes:
    gdf = _pivot_si_couleur(df, g).set_index(g["x"])
    if not g.get("couleur"):
        gdf = gdf[[g["y"]]]
    fig, ax = plt.subplots(figsize=(10, 5.5), dpi=150)
    kind = {"barres": "bar", "barres_horizontales": "barh", "ligne": "line", "camembert": "pie"}[g["type"]]
    if kind == "pie":
        gdf.iloc[:, 0].plot.pie(ax=ax, autopct="%1.0f%%", ylabel="")
    else:
        extra = {"marker": "o"} if kind == "line" else {}
        gdf.plot(kind=kind, ax=ax, color=None if g.get("couleur") else BLEU, legend=bool(g.get("couleur")), **extra)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y" if kind != "barh" else "x", alpha=0.3)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:,.0f}".replace(",", " ")))
    ax.set_title(titre, loc="left", fontsize=13, color=BLEU, fontweight="bold")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def csv(df: pd.DataFrame) -> bytes:
    # ; et utf-8-sig : s'ouvre directement et proprement dans Excel en français
    return df.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
