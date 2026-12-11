"""Data Copilot commercial – interface Streamlit.

Lancement : streamlit run app.py
"""
from __future__ import annotations

import io
from datetime import datetime

import pandas as pd
import plotly.express as px
import streamlit as st

from src import agent_kpi, catalog, commentary, config, db, export, quality
from src.llm import DEFAULT_MODELS, get_llm
from src.texte import md

st.set_page_config(page_title="Data Copilot commercial", page_icon="📊", layout="wide")

FOURNISSEURS = ["mock", "groq", "claude", "openai"]


# ------------------------------------------------------------------ état
@st.cache_resource(show_spinner="Contrôle qualité de la base…")
def rapport_qualite(source: str):
    config.activer_source(source)  # le cache peut s'exécuter dans un autre fil : on fixe la source
    return quality.analyser()


@st.cache_resource(show_spinner="Préparation de la base…")
def preparer(source: str):
    return db.preparer_base(source)


def llm():
    key = (st.session_state.provider, st.session_state.model)
    if st.session_state.get("_llm_key") != key:
        st.session_state._llm = get_llm(*key)
        st.session_state._llm_key = key
    return st.session_state._llm


def quota_ok() -> bool:
    n = st.session_state.get("nb_questions", 0)
    if n >= config.MAX_QUESTIONS_PAR_SESSION:
        st.warning(f"Limite de {config.MAX_QUESTIONS_PAR_SESSION} questions atteinte pour cette session (protection de la clé API).")
        return False
    st.session_state.nb_questions = n + 1
    return True


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M")


def graphique_plotly(df, g):
    if g.get("type") in (None, "aucun") or df.empty:
        return None
    kw = dict(x=g["x"], y=g["y"], color=g.get("couleur"), color_discrete_sequence=["#1F4E79", "#A6A6A6", "#C00000",
                                                                                   "#2E75B6", "#ED7D31", "#70AD47"])
    if g["type"] == "barres":
        fig = px.bar(df, barmode="group", **kw)
    elif g["type"] == "barres_horizontales":
        fig = px.bar(df, orientation="h", barmode="group", **{**kw, "x": g["y"], "y": g["x"]})
    elif g["type"] == "ligne":
        fig = px.line(df, markers=True, **kw)
    else:
        fig = px.pie(df, names=g["x"], values=g["y"], color_discrete_sequence=kw["color_discrete_sequence"])
    fig.update_layout(margin=dict(l=10, r=10, t=30, b=10), height=420, legend_title_text="")
    return fig


def boutons_export(prefix, df, g, xlsx: bytes, pptx: bytes, titre: str):
    c1, c2, c3, c4 = st.columns(4)
    c1.download_button("⬇ Excel", xlsx, f"{prefix}_{stamp()}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"x{prefix}{id(df)}")
    c2.download_button("⬇ PowerPoint", pptx, f"{prefix}_{stamp()}.pptx",
                       "application/vnd.openxmlformats-officedocument.presentationml.presentation", key=f"p{prefix}{id(df)}")
    if g.get("type") not in (None, "aucun") and not df.empty:
        c3.download_button("⬇ PNG", export.png(df, g, titre), f"{prefix}_{stamp()}.png", "image/png", key=f"i{prefix}{id(df)}")
    c4.download_button("⬇ CSV", export.csv(df), f"{prefix}_{stamp()}.csv", "text/csv", key=f"c{prefix}{id(df)}")


# ------------------------------------------------------------------ barre latérale
with st.sidebar:
    st.title("📊 Data Copilot")
    st.caption("Fiabiliser → explorer → commenter")
    SOURCES = config.sources()
    cles = list(SOURCES)
    st.selectbox("Source de données", cles, index=cles.index(config.SOURCE_DEFAUT) if config.SOURCE_DEFAUT in cles else 0,
                 format_func=lambda k: SOURCES[k].get("libelle", k), key="source",
                 help="Chaque source est décrite par un dictionnaire YAML dans le dossier config/.")
    source = st.session_state.source
    config.activer_source(source)
    preparer(source)
    if st.session_state.get("_source_precedente") not in (None, source):
        # nouvelle base : les réponses précédentes ne la concernent plus
        for k in [k for k in st.session_state if k == "reponses" or k == "plan_qualite" or k.startswith("com_")]:
            del st.session_state[k]
    st.session_state._source_precedente = source
    info = config.info_source()
    if info.get("description"):
        st.caption(md(info["description"]))
    if info.get("licence"):
        st.caption(f"Source : [{info.get('credit', info.get('libelle'))}]({info.get('url', '')}) · licence {info['licence']}")
    idx = FOURNISSEURS.index(config.LLM_PROVIDER) if config.LLM_PROVIDER in FOURNISSEURS else 0
    st.selectbox("Fournisseur LLM", FOURNISSEURS, index=idx, key="provider",
                 help="« mock » fonctionne sans clé (réponses de démonstration).")
    defaut = config.LLM_MODEL if st.session_state.provider == config.LLM_PROVIDER and config.LLM_MODEL \
        else DEFAULT_MODELS[st.session_state.provider]
    st.text_input("Modèle", value=defaut, key="model")
    rq = rapport_qualite(source)
    st.metric("Fiabilité des données", f"{int(rq.score)}/100")
    st.progress(rq.score / 100)
    with st.expander("Tables disponibles"):
        for t, spec in catalog.tables().items():
            st.markdown(f"**{t}** – {md(spec.get('description', ''))}")
    try:
        s = llm().stats
        st.caption(f"Appels LLM : {s.appels} · {s.secondes:.1f} s · tokens {s.tokens_entree}/{s.tokens_sortie}")
    except Exception as e:  # clé manquante
        st.error(f"LLM indisponible : {e}")

tab_kpi, tab_qualite, tab_codir = st.tabs(["💬 Copilote KPI", "🧹 Qualité des données", "📝 Commentaire CODIR"])

# ------------------------------------------------------------------ 1. Copilote KPI
with tab_kpi:
    st.subheader("Posez une question sur vos ventes")
    st.caption(f"Les chiffres viennent de la base (fiabilité {int(rq.score)}/100). Le LLM écrit le SQL et commente, il ne calcule rien.")
    exemples = catalog.load().get("exemples_questions") or []
    cols = st.columns(max(1, len(exemples)))
    for c, ex in zip(cols, exemples):
        if c.button(ex, width="stretch"):
            st.session_state.question_kpi = ex
    st.session_state.setdefault("reponses", [])

    q = st.chat_input(catalog.load().get("question_exemple", "Posez votre question…"))
    q = q or st.session_state.pop("question_kpi", None)
    if q and quota_ok():
        with st.spinner("L'agent interroge la base…"):
            try:
                r = agent_kpi.demander(q, llm(), agent_kpi.historique_conversation(st.session_state.reponses))
            except Exception as e:
                r = agent_kpi.ReponseKPI(question=q, erreur=str(e))
        st.session_state.reponses.append(r)

    for i, r in enumerate(reversed(st.session_state.reponses)):
        with st.container(border=True):
            st.markdown(f"**❓ {md(r.question)}**")
            if r.erreur:
                st.error(md(r.erreur))
            st.markdown(md(r.reponse))
            for a in r.ambiguites:
                st.info("❔ " + md(a))
            for d in r.definitions:
                st.caption("📐 " + md(d))
            for a in r.avertissements:
                st.info("ℹ " + md(a))
            if r.classements_incorrects:
                st.warning("⚠ Classement à vérifier : " + md(" · ".join(r.classements_incorrects)))
            if r.chiffres_non_verifies:
                st.warning("⚠ Chiffres absents des données, à vérifier : " + md(", ".join(r.chiffres_non_verifies)))
            elif r.reponse and not r.resultat.empty and not r.classements_incorrects:
                st.caption("✔ Chiffres et classements vérifiés automatiquement dans le résultat SQL.")
            fig = graphique_plotly(r.resultat, r.graphique)
            if fig:
                st.plotly_chart(fig, width="stretch", key=f"fig{i}{id(r)}")
            with st.expander("Données et SQL"):
                st.dataframe(r.resultat, width="stretch")
                st.code(r.sql or "(aucune requête)", language="sql")
                st.caption(f"Tables fournies à l'agent : {', '.join(r.tables_utilisees)} · essais SQL : {r.essais}")
            if not r.resultat.empty:
                boutons_export("reponse", r.resultat, r.graphique,
                               export.excel_reponse(r.question, r.resultat, r.graphique, r.sql, rq.score,
                                                    " ".join([r.reponse] + r.definitions + r.avertissements)),
                               export.pptx_reponse(r.question, " ".join([r.reponse] + r.definitions + r.avertissements),
                                                   r.resultat, r.graphique,
                                                   f"Source : {info.get('libelle', source)} · fiabilité {int(rq.score)}/100"),
                               r.question)

# ------------------------------------------------------------------ 2. Qualité
with tab_qualite:
    st.subheader("Contrôle qualité des données")
    c1, c2 = st.columns([1, 3])
    c1.metric("Score global", f"{int(rq.score)}/100")
    c2.bar_chart(rq.score_par_table, horizontal=True, height=200)
    df_q = rq.to_frame()
    seulement = st.toggle("Afficher uniquement les contrôles en anomalie", value=True)
    st.dataframe(df_q.query("Anomalies > 0") if seulement else df_q, width="stretch", hide_index=True)

    for ctrl in [c for c in rq.controles if c.anomalies]:
        with st.expander(f"{ctrl.table} · {ctrl.controle} — {ctrl.anomalies} anomalie(s)"):
            st.caption(md(ctrl.correction))
            st.dataframe(ctrl.exemples, width="stretch", hide_index=True)

    if st.button("🧠 Plan d'action priorisé (LLM)") and quota_ok():
        with st.spinner("Analyse…"):
            st.session_state.plan_qualite = quality.synthese(rq, llm())
    if st.session_state.get("plan_qualite"):
        st.info(md(st.session_state.plan_qualite))

    detail = rq.anomalies_detaillees()
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as xw:
        df_q.to_excel(xw, sheet_name="Synthèse", index=False)
        detail.to_excel(xw, sheet_name="Anomalies à corriger", index=False)
        for name in ("Synthèse", "Anomalies à corriger"):
            xw.sheets[name].autofilter(0, 0, 0, max(1, len(df_q.columns if name == "Synthèse" else detail.columns)) - 1)
            xw.sheets[name].set_column(0, 12, 22)
    st.download_button("⬇ Exporter les anomalies (Excel)", buf.getvalue(), f"qualite_{stamp()}.xlsx")

# ------------------------------------------------------------------ 3. Commentaire CODIR
with tab_codir:
    st.subheader("Commentaire mensuel pour le comité de direction")
    mois = commentary.mois_disponibles()
    m = st.selectbox("Mois", mois, format_func=commentary.libelle_mois)
    faits, reg, cat = commentary.calculer_faits(m)
    gf = faits["global"]
    lib_region = faits["axes"]["region"]
    k = st.columns(4)
    k[0].metric("CA", gf["ca_fmt"], None if gf["var_n1_fmt"] == "n.d." else gf["var_n1_fmt"] + " vs N-1")
    k[1].metric("Atteinte objectif", gf["atteinte_objectif_fmt"],
                help=None if commentary.a_objectifs() else "Pas d'objectifs dans cette source.")
    k[2].metric("Taux de marge", gf["taux_marge_fmt"],
                None if gf["evol_taux_marge_n1_fmt"] == "n.d." else gf["evol_taux_marge_n1_fmt"] + " vs N-1",
                help=None if commentary.a_marge() else "Pas de coût de revient dans cette source.")
    k[3].metric("Fiabilité données", f"{int(rq.score)}/100")
    series = {"ca": "CA", "ca_n1": "CA N-1", "objectif": "Objectif"}
    if reg["objectif"].isna().all():
        series.pop("objectif")
    st.plotly_chart(graphique_plotly(
        reg[["region", *series]].rename(columns={**series, "region": lib_region})
        .melt(id_vars=lib_region, var_name="série", value_name="montant"),
        {"type": "barres", "x": lib_region, "y": "montant", "couleur": "série"}), width="stretch")

    if st.button("✍️ Rédiger le commentaire") and quota_ok():
        with st.spinner("Rédaction…"):
            st.session_state[f"com_{m}"] = commentary.generer(m, llm())
    com = st.session_state.get(f"com_{m}")
    if com:
        st.markdown(md(com.texte))
        if com.chiffres_non_verifies:
            st.warning("⚠ Chiffres absents des données calculées, à vérifier : " + md(", ".join(com.chiffres_non_verifies)))
        else:
            st.success("✔ Tous les chiffres du commentaire proviennent des données calculées.")
        long = com.tableau_regions[["region", "ca"]]
        boutons_export("codir", long, {"type": "barres", "x": "region", "y": "ca"},
                       export.excel_commentaire(com), export.pptx_commentaire(com),
                       f"CA par {lib_region.lower()} – {commentary.libelle_mois(m)}")
