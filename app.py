import streamlit as st

st.title("Mon logiciel de trésorerie")

# Initialiser la liste
if "mouvements" not in st.session_state:
    st.session_state.mouvements = []

# Menu de navigation
page = st.sidebar.selectbox("Menu", ["Saisie", "Compta générale", "Statistiques"])

# Fonction pour calculer les totaux
def calculer_totaux():
    total_entrees = 0
    total_sorties = 0
    for m in st.session_state.mouvements:
        if m["type"] == "Entrée":
            total_entrees += m["montant"]
        else:
            total_sorties += m["montant"]
    solde = total_entrees - total_sorties
    return total_entrees, total_sorties, solde

if page == "Saisie":
    st.header("Ajouter un mouvement")
    
    nom = st.text_input("Nom du mouvement")
    montant = st.number_input("Montant", min_value=0.0, step=0.01)
    type_mouvement = st.selectbox("Type", ["Entrée", "Sortie"])

    if st.button("Ajouter"):
        if nom:
            mouvement = {
                "nom": nom,
                "montant": montant,
                "type": type_mouvement
            }
            st.session_state.mouvements.append(mouvement)
            st.success("Mouvement ajouté !")
        else:
            st.warning("Merci de mettre un nom.")

    st.subheader("Liste des mouvements")
    if st.session_state.mouvements:
        for m in st.session_state.mouvements:
            st.write(f"{m['nom']} - {m['montant']} CHF ({m['type']})")
    else:
        st.write("Aucun mouvement pour le moment.")

elif page == "Compta générale":
    st.header("Compta générale")
    
    total_entrees, total_sorties, solde = calculer_totaux()
    
    col1, col2, col3 = st.columns(3)
    col1.metric("Total Entrées", f"{total_entrees:.2f} CHF")
    col2.metric("Total Sorties", f"{total_sorties:.2f} CHF")
    col3.metric("Solde", f"{solde:.2f} CHF")
    
    st.subheader("Détail des mouvements")
    if st.session_state.mouvements:
        for m in st.session_state.mouvements:
            st.write(f"{m['nom']} - {m['montant']} CHF ({m['type']})")
    else:
        st.write("Aucun mouvement pour le moment.")