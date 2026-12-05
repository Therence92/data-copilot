"""Mise en forme des textes affichés dans Streamlit."""
from __future__ import annotations

import re


def md(texte) -> str:
    """Échappe le symbole $ pour Streamlit.

    st.write / st.markdown interprètent le texte entre deux $ comme une formule LaTeX :
    « 1 000 R$ ... 2 000 R$ » s'afficherait en italique illisible. On écrit donc \\$,
    qui s'affiche comme un simple $. Un $ déjà échappé n'est pas modifié.
    """
    if texte is None:
        return ""
    return re.sub(r"(?<!\\)\$", r"\\$", str(texte))
