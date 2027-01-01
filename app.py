import os
from dotenv import load_dotenv
load_dotenv()

from flask import Flask, request, jsonify
import requests
import threading
import time
import re
import unicodedata
import google.generativeai as genai
from pymongo import MongoClient
from datetime import datetime, timedelta
# --- GEMINI AVEC 1 SEULE CLE ---
import google.generativeai as genai
import gspread
from google.oauth2.service_account import Credentials

def generer_avec_rotation(prompt_texte):
    cle = os.getenv("GEMINI_API_KEY")
    try:
        genai.configure(api_key=cle)
        model = genai.GenerativeModel("gemini-3.5-flash-lite")
        reponse = model.generate_content(prompt_texte)
        return reponse.text
    except Exception as e:
        print(f"Erreur Gemini : {e}")
        return "Désolé, petit souci, tu peux répéter ?"

app = Flask(__name__)

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "mon_code_123")
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN")
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
ADMIN_PHONE_NUMBER = os.getenv("ADMIN_PHONE_NUMBER", "22384921279")  
MODE_BOSS_ACTIF = {"actif": True}

# --- MEMOIRE LONGUE AVEC MONGO ---
MONGO_URI = os.getenv("MONGO_URI", "")
mongo_client = None
prospects_collection = None

try:
    if MONGO_URI:
        mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
        mongo_client.admin.command('ping')
        db = mongo_client["jm_bot_db"]
        prospects_collection = db["prospects"]
        print("✅ Mongo connecté - Mémoire longue active")
    else:
        print("⚠️ MONGO_URI manquant - bot sans mémoire longue")
except Exception as e:
    print(f"❌ Erreur Mongo: {e}")
    mongo_client = None

def get_prospect(telephone):
    """Retrouve un patron qui a déjà parlé au bot"""
    if prospects_collection is None:
        return None
    try:
        return prospects_collection.find_one({"telephone": telephone})
    except:
        return None

def migrer_anciens_prospects():
    if prospects_collection is None:
        return
    try:
        for ancien_champ in ("phone", "téléphone"):
            for prospect in prospects_collection.find({ancien_champ: {"$exists": True}}):
                telephone = prospect.get(ancien_champ)
                if ancien_champ == "téléphone" and prospect.get("telephone"):
                    telephone = prospect["telephone"]
                champs_a_definir = {"nom": prospect.get("nom") or ""}
                if ancien_champ == "phone" or telephone is not None:
                    champs_a_definir["telephone"] = telephone
                prospects_collection.update_one(
                    {"_id": prospect["_id"]},
                    {
                        "$set": champs_a_definir,
                        "$unset": {ancien_champ: ""}
                    }
                )
        prospects_collection.update_many(
            {"nom": {"$exists": False}},
            {"$set": {"nom": ""}}
        )
    except Exception as e:
        print(f"Erreur migration prospects: {e}")

migrer_anciens_prospects()
# --- CONFIG GOOGLE SHEET ---
GSPREAD_SERVICE_ACCOUNT_FILE = os.getenv("GSPREAD_SERVICE_ACCOUNT_FILE", "credentials.json")
GSPREAD_WORKSHEET_NAME = os.getenv("GSPREAD_WORKSHEET_NAME", "JM_BOT")

# --- LIRE LE CATALOGUE GOOGLE SHEET ---
def get_catalogue():
    try:
        creds = Credentials.from_service_account_file(
            GSPREAD_SERVICE_ACCOUNT_FILE,
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly",
                    "https://www.googleapis.com/auth/drive.readonly"]
        )
        client = gspread.authorize(creds)
        sheet = client.open(GSPREAD_WORKSHEET_NAME).sheet1
        return sheet.get_all_records()
    except Exception as e:
        print(f"Erreur Sheet: {e}")
        return []
    # === À COLLER ICI : JUSTE APRÈS get_catalogue(), AVANT save_prospect ===

def envoyer_photo_whatsapp(numero_client, lien_photo):
    # Fonction pour envoyer une photo, tu ne l'as pas encore dans ton app.py
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp",
        "to": numero_client,
        "type": "image",
        "image": {"link": lien_photo}
    }
    r = requests.post(url, headers=headers, json=payload)
    print("Envoi photo:", r.status_code, r.text)

def convertir_lien_drive(lien):
    # Si c'est déjà un bon lien, on ne touche pas
    if not lien:
        return lien
    if "uc?export=download" in lien:
        return lien
    # Si c'est un lien Drive normal : /file/d/ID/view
    if "/d/" in lien:
        try:
            id_photo = lien.split("/d/")[1].split("/")[0]
            return f"https://drive.google.com/uc?export=download&id={id_photo}"
        except:
            return lien
    return lien

def get_produit(code):
    # code = P001 ou R001 ou I001
    catalogue = get_catalogue()  # On prend ton catalogue déjà existant
    for ligne in catalogue:
        if ligne.get("Code") == code:
            return {
                "nom": ligne.get("Nom produit"),
                "prix": ligne.get("Prix"),
                "photo": ligne.get("Photo"),
                "stock": ligne.get("Stock"),
                "description": ligne.get("Description")
            }
    return None

def envoyer_produit(client_id, code):
    produit = get_produit(code)
    if produit:
        # 1. On envoie d'abord la PHOTO du Sheet   
        if produit["photo"]:
            photo_bonne = convertir_lien_drive(produit["photo"])
            envoyer_photo_whatsapp(client_id, photo_bonne)
        # 2. Puis on envoie le texte
        envoyer_message_client(client_id, f"{produit['nom']} - {produit['prix']} FCFA\n{produit['description']}\nTu veux que je te réserve ?")
      
def save_prospect(telephone, data):
    """Sauvegarde un patron : nom, boutique, ce qu'il veut, budget"""
    if prospects_collection is None:
        return False
    try:
        data["telephone"] = telephone
        maintenant = datetime.now()
        data["updated_at"] = maintenant
        data["last_message"] = maintenant
        champs_creation = {"created_at": datetime.now()}
        if "nom" not in data:
            champs_creation["nom"] = ""
        prospects_collection.update_one(
            {"telephone": telephone},
            {"$set": data, "$setOnInsert": champs_creation},
            upsert=True
        )
        for champ in ("relance_24h", "relance_72h"):
            prospects_collection.update_one(
                {"telephone": telephone, champ: {"$exists": False}},
                {"$set": {champ: False}}
            )
        return True
    except Exception as e:
        print(f"Erreur save prospect: {e}")
        return False

def marquer_lu(message_id):
    # Met le Vu bleu sur le message du client
    if not message_id:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id
    }
    try:
        requests.post(url, headers=headers, json=payload)
        print("Vu bleu envoyé")
    except Exception as e:
        print(f"Erreur vu bleu: {e}")

def montrer_en_train_decrire(numero_client, stop_event):
    # Renvoie "en train d'écrire" toutes les 4 secondes, tant que Gemini réfléchit
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": numero_client,
        "type": "typing_indicator",
        "typing_indicator": {"type": "text"}
    }
    while not stop_event.is_set():
        try:
            requests.post(url, headers=headers, json=payload)
            print("Typing renvoyé")
        except Exception as e:
            print(f"Erreur typing: {e}")
        stop_event.wait(4)

def montrer_typing(message_id_client):
    try:
        requests.post(
            f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages",
            headers={
                "Authorization": f"Bearer {WHATSAPP_TOKEN}",
                "Content-Type": "application/json"
            },
            json={
                "messaging_product": "whatsapp",
                "status": "read",
                "message_id": message_id_client,
                "typing_indicator": {"type": "text"}
            }
        )
    except:
        pass

def envoyer_message_client(numero_client, texte, media_url=None, media_type=None):
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json"
    }
    if media_url and media_type in ("image", "video"):
        contenu_media = {"link": media_url}
        if texte:
            contenu_media["caption"] = texte
        payload = {
            "messaging_product": "whatsapp",
            "to": numero_client,
            "type": media_type,
            media_type: contenu_media
        }
    else:
        payload = {
            "messaging_product": "whatsapp",
            "to": numero_client,
            "type": "text",
            "text": {"body": texte}
        }
    r = requests.post(url, headers=headers, json=payload)
    print("Envoi:", r.status_code, r.text)
    return r

def normaliser_texte_recherche(texte):
    texte = unicodedata.normalize("NFD", texte.casefold())
    return "".join(caractere for caractere in texte if unicodedata.category(caractere) != "Mn").strip()

def extraire_commande_envoie(texte):
    debut = re.match(r"^\s*envoie\s+(?:à|a)\b", texte, flags=re.IGNORECASE)
    if not debut:
        return None

    commande = texte[debut.end():].strip()
    separateur = re.search(r"\s*:\s*", commande)
    if separateur is None:
        separateur = re.search(r"\s+que\s+", commande, flags=re.IGNORECASE)
    if separateur is None:
        return "", ""

    destinataire = commande[:separateur.start()].strip()
    message = commande[separateur.end():].strip()
    return destinataire, message

def trouver_destinataires_boss(destinataire):
    if prospects_collection is None:
        return []

    recherche = normaliser_texte_recherche(destinataire)
    mots = set(re.findall(r"[a-z0-9]+", recherche))
    prospects = list(prospects_collection.find())

    def prospect_admissible(prospect):
        return bool(prospect.get("telephone"))

    if re.search(r"\bcontacts?\s+de\b", recherche):
        return [prospect for prospect in prospects if prospect_admissible(prospect)]

    mots_generiques = {
        "tous", "ceux", "clients", "client", "les", "mes", "de", "qui", "m", "ont",
        "ecrit", "depuis", "pas", "plus", "24", "h", "hier", "72", "3", "jours",
        "vente", "demo", "accueil", "contacts", "contact", "et", "en"
    }
    for prospect in prospects:
        champs_recherche = [
            normaliser_texte_recherche(str(prospect.get(champ) or ""))
            for champ in ("nom", "telephone")
        ]
        champs_recherche = [champ for champ in champs_recherche if champ]
        recherche_directe = bool(recherche) and not (mots & mots_generiques) and any(
            recherche in champ or champ in recherche for champ in champs_recherche
        )
        correspondance_mot = any(
            mot not in mots_generiques
            and len(mot) >= 2
            and any(mot in champ or champ in mot for champ in champs_recherche)
            for mot in mots
        )
        chiffres_recherche = "".join(re.findall(r"\d", recherche))
        correspondance_telephone = False
        if len(chiffres_recherche) >= 4:
            correspondance_telephone = any(
                chiffres_champ
                and (
                    chiffres_recherche in chiffres_champ
                    or chiffres_champ in chiffres_recherche
                )
                for chiffres_champ in (
                    "".join(re.findall(r"\d", champ))
                    for champ in champs_recherche
                )
            )
        if (recherche_directe or correspondance_mot or correspondance_telephone) and prospect_admissible(prospect):
            return [prospect]

    a_ecrit = re.search(r"\b(?:pas|plus)\s+ecrit\s+depuis\b", recherche) is not None
    duree_72h = (
        "72h" in recherche
        or re.search(r"\b72\s+h\b", recherche) is not None
        or "depuis 72" in recherche
        or "3 jours" in recherche
    )
    duree_24h = (
        "24h" in recherche
        or re.search(r"\b24\s+h\b", recherche) is not None
        or "depuis 24" in recherche
        or "hier" in mots
    )
    inactif_72h = a_ecrit and duree_72h
    inactif_24h = a_ecrit and duree_24h
    recent_72h = "tous" in mots and duree_72h
    recent_24h = "tous" in mots and duree_24h

    etapes = {
        etape for etape in ("vente", "demo", "accueil")
        if etape in mots
    }
    if not (
        "tous" in mots or inactif_72h or inactif_24h
        or recent_72h or recent_24h or etapes
    ):
        return []

    maintenant = datetime.now()
    resultats = []
    for prospect in prospects:
        if not prospect_admissible(prospect):
            continue
        if etapes and prospect.get("etape") not in etapes:
            continue

        if inactif_72h or inactif_24h or recent_72h or recent_24h:
            dernier_message = prospect.get("last_message")
            if not isinstance(dernier_message, datetime):
                continue
            maintenant_prospect = (
                datetime.now(dernier_message.tzinfo)
                if dernier_message.tzinfo
                else maintenant
            )
            age = maintenant_prospect - dernier_message
            if inactif_72h and not age > timedelta(hours=72):
                continue
            if inactif_24h and not age > timedelta(hours=24):
                continue
            if recent_72h and not timedelta(0) <= age < timedelta(hours=72):
                continue
            if recent_24h and not timedelta(0) <= age < timedelta(hours=24):
                continue
        resultats.append(prospect)

    return resultats

def faire_relance_manuelle():
    if prospects_collection is None:
        return "Mongo n'est pas connecté, je ne peux pas relancer les clients."

    maintenant = datetime.now()
    relances_24h = 0
    relances_72h = 0

    for prospect in prospects_collection.find():
        last_message = prospect.get("last_message")
        if not last_message:
            continue

        heures_sans_message = (maintenant - last_message).total_seconds() / 3600
        etape = prospect.get("etape", "accueil")
        if etape not in ("demo", "vente"):
            continue

        nom = prospect.get("nom") or "client"
        activite = prospect.get("activite") or "ton activité"

        if 24 < heures_sans_message < 72 and not prospect.get("relance_24h", False):
            envoyer_message_client(
                prospect["telephone"],
                f"Salut {nom}, c'est ton assistant, tu avais vu la démo pour ta boutique {activite}, tu veux qu'on avance ? Réponds OUI si tu veux."
            )
            prospects_collection.update_one(
                {"_id": prospect["_id"]},
                {"$set": {"relance_24h": True}}
            )
            relances_24h += 1
        elif heures_sans_message > 72 and not prospect.get("relance_72h", False):
            envoyer_message_client(
                prospect["telephone"],
                f"Salut {nom}, ça fait 3 jours, on en était à la création de ton bot pour {activite}. On lance ? C'est le bon moment."
            )
            prospects_collection.update_one(
                {"_id": prospect["_id"]},
                {"$set": {"relance_72h": True}}
            )
            relances_72h += 1

    return f"J'ai relancé {relances_24h} clients en 24h et {relances_72h} clients en 72h"

def envoyer_boutons_verts(numero_client, texte, boutons):
     url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
     headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
     liste = []
     for i, b in enumerate(boutons[:3]):
        liste.append({"type": "reply", "reply": {"id": f"btn_{i}", "title": b[:20]}})
     payload = {"messaging_product": "whatsapp", "to": numero_client, "type": "interactive", "interactive": {"type": "button", "body": {"text": texte}, "action": {"buttons": liste}}}
     r = requests.post(url, headers=headers, json=payload)
     print("Envoi boutons:", r.status_code, r.text)
     return r

@app.route("/", methods=["GET"])
def accueil():
    return "Bot en ligne ✅"

@app.route("/webhook", methods=["GET"])
def verifier():
    if request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge")
    return "Erreur", 403
@app.route("/webhook", methods=["POST"])
def recevoir():
    data = request.get_json()
    def run_avec_contexte():
        with app.app_context():
            traiter_message(data)
    threading.Thread(target=run_avec_contexte).start()
    return "OK", 200
def traiter_message(data):
    try:
        entry_check = data["entry"][0]["changes"][0]["value"]
        # Si c'est un statut "sent / lu", pas un vrai message, on s'arrête et on dit OK
        if "statuses" in entry_check:
            return "OK", 200
        if "messages" not in entry_check:
            return "OK", 200
    except:
        return "OK", 200
    # --- Fin anti-boucle, ton code normal continue en dessous ---
    print(data)
    try:
        entry = data["entry"][0]["changes"][0]["value"]
        if "messages" in entry:
            msg = entry["messages"][0]    
            numero_client = msg["from"]
            message_id_client = msg.get("id")
            montrer_typing(message_id_client)
            # On ne met PAS de time.sleep, sinon WhatsApp coupe avant la réponse de Gemini
            message_id = msg.get("id")
            marquer_lu(message_id)
            historique = []
            reponse = ""
            # --- LIRE AUSSI LES CLICS SUR LES BOUTONS VERTS ---
            texte = ""
            if "text" in msg:
                texte = msg["text"].get("body", "")
            elif "interactive" in msg:
                texte = msg.get("interactive", {}).get("button_reply", {}).get("title", "")
                if texte:
                    print(f"Bouton cliqué : {texte}")
            media_type = msg.get("media_type")
            media_url = msg.get("media_url")
            media_object = None
            if not media_type:
                for type_media in ("image", "video"):
                    if msg.get(type_media):
                        media_type = type_media
                        media_object = msg[type_media]
                        break
            if media_type:
                media_type = str(media_type).lower().split("/", 1)[0]
                media_object = media_object or msg.get(media_type)
                if isinstance(media_object, dict):
                    media_url = media_url or media_object.get("media_url") or media_object.get("url") or media_object.get("link")
                    if not texte:
                        texte = media_object.get("caption", "")
                if not texte:
                    texte = msg.get("caption", "")
            print(f"TEXTE RECU: {texte} | NUMERO: {numero_client}")
            prospect = get_prospect(numero_client)
            if prospect is None:
                prospect = {
                    "telephone": numero_client,
                    "etape": "accueil",
                    "nom": "",
                    "activite": "",
                    "entreprise": "",
                    "quartier": "",
                    "historique": []
                }
            etape = prospect.get("etape", "accueil")
            # --- PARTIE 1 : C'EST LE BOSS OU UN PATRON ? ---
            texte_bas_mood = texte.strip().lower()
            if numero_client.replace("+", "").replace(" ", "").endswith("84921279"):
                if texte_bas_mood == "mood boss":
                    MODE_BOSS_ACTIF["actif"] = True
                    envoyer_message_client(numero_client, "👑 C'est noté Boss, je suis en Mood Boss. Tu peux me donner tes commandes.")
                    return "OK"
                if texte_bas_mood == "mood client":
                    MODE_BOSS_ACTIF["actif"] = False
                    # On efface ton ancien test pour recommencer comme un vrai nouveau client
                    if prospects_collection is not None:
                        prospects_collection.delete_one({"telephone": numero_client})
                    envoyer_message_client(numero_client, "Ok, je suis en Mood Client. Je vais te parler comme un vrai client. Envoie Salut pour commencer.")
                    return "OK"

            numero_nettoye = numero_client.replace("+", "").replace(" ", "")
            if numero_nettoye.endswith("84921279") and MODE_BOSS_ACTIF["actif"]:
                is_boss = True
            else:
                is_boss = False

            if is_boss:
                print(f"👑 Message du BOSS: {texte}")
                # --- PARTIE 3 : COMMANDES DU BOSS ---
                texte_bas = texte.lower()
                reponse_boss = ""
 
                if texte_bas.strip() == "liste clients":
                    try:
                        if prospects_collection is None:
                            reponse_boss = "Boss, Mongo n'est pas connecté."
                        else:
                            clients_connus = []
                            for prospect_connu in prospects_collection.find():
                                nom_connu = str(prospect_connu.get("nom") or "").strip()
                                telephone_connu = str(prospect_connu.get("telephone") or "").strip()
                                if nom_connu or telephone_connu:
                                    etape_connue = prospect_connu.get("etape") or "inconnue"
                                    numero_ligne = len(clients_connus) + 1
                                    if nom_connu:
                                        identite = f"{nom_connu} - {telephone_connu}" if telephone_connu else nom_connu
                                        ligne_client = f"{numero_ligne}. {identite} - {etape_connue}"
                                    else:
                                        ligne_client = f"{numero_ligne}. {telephone_connu}"
                                    clients_connus.append(ligne_client)
                            reponse_boss = (
                                ", ".join(clients_connus)
                                if clients_connus
                                else "Je ne connais encore aucun client avec un nom."
                            )
                    except Exception as e:
                        reponse_boss = f"Boss, erreur liste clients : {e}"
                    envoyer_message_client(numero_client, reponse_boss)
                    return "OK"

                commande_envoie = extraire_commande_envoie(texte)
                if commande_envoie is not None:
                    destinataire, message = commande_envoie
                    if not destinataire or not message:
                        envoyer_message_client(
                            numero_client,
                            "Indique le destinataire et le message après « : » ou « que »."
                        )
                        return "OK"
                    if media_type in ("image", "video") and not media_url:
                        envoyer_message_client(
                            numero_client,
                            "Je n'ai pas trouvé le lien de la photo ou de la vidéo à transférer."
                        )
                        return "OK"
                    try:
                        destinataires = trouver_destinataires_boss(destinataire)
                    except Exception as e:
                        print(f"Erreur recherche destinataires Boss: {e}")
                        envoyer_message_client(numero_client, "Je n'ai pas pu consulter les prospects.")
                        return "OK"

                    if not destinataires:
                        reponse_boss = "Je n'ai trouvé personne qui correspond à ta demande"
                    else:
                        envoyes = []
                        echecs = 0
                        for client in destinataires:
                            nom_client = client.get("nom") or "client"
                            contenu = (
                                message if media_type in ("image", "video")
                                else f"Salut {nom_client},\n{message}"
                            )
                            try:
                                resultat = envoyer_message_client(
                                    client["telephone"],
                                    contenu,
                                    media_url=media_url if media_type in ("image", "video") else None,
                                    media_type=media_type if media_type in ("image", "video") else None
                                )
                            except requests.RequestException as e:
                                print(f"Erreur envoi commande Boss à {client.get('telephone')}: {e}")
                                echecs += 1
                                continue
                            if resultat is not None and 200 <= resultat.status_code < 300:
                                envoyes.append(client)
                            else:
                                echecs += 1

                        if len(envoyes) == 1 and envoyes[0].get("nom"):
                            reponse_boss = f"C'est fait, j'ai envoyé à {envoyes[0]['nom']}"
                        elif envoyes:
                            nombre = len(envoyes)
                            libelle = "client" if nombre == 1 else "clients"
                            reponse_boss = f"C'est fait, j'ai envoyé à {nombre} {libelle}"
                        else:
                            reponse_boss = "L'envoi a échoué pour tous les destinataires."
                        if echecs and envoyes:
                            reponse_boss += f" Échec pour {echecs} destinataire(s)."

                    envoyer_message_client(numero_client, reponse_boss)
                    return "OK"

                if texte_bas == "relance":
                    reponse_boss = faire_relance_manuelle()
                    envoyer_message_client(numero_client, reponse_boss)
                    return "OK"

                # Commande 1 : Combien de personnes aujourd'hui ?
                if "combien" in texte_bas and ("personne" in texte_bas or "contact" in texte_bas or "patron" in texte_bas):
                    try:
                        if prospects_collection is not None:
                            total = prospects_collection.count_documents({})
                            # On compte ceux d'aujourd'hui
                            debut_jour = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
                            total_aujourdhui = prospects_collection.count_documents({"created_at": {"$gte": debut_jour}})
                            reponse_boss = f"👑 Boss, voici les chiffres :\n\nTotal depuis le début : {total} personnes\nAujourd'hui : {total_aujourdhui} personnes"
                        else:
                            reponse_boss = "👑 Boss, Mongo n'est pas connecté pour l'instant, je ne peux pas compter."
                    except Exception as e:
                        reponse_boss = f"👑 Boss, erreur pour compter : {e}"

                # Commande 2 : Liste des patrons
                elif "liste" in texte_bas or "qui" in texte_bas and "contact" in texte_bas:
                    try:
                        if prospects_collection is not None:
                            derniers = list(prospects_collection.find().sort("created_at", -1).limit(10))
                            if not derniers:
                                reponse_boss = "👑 Boss, personne ne m'a encore contacté."
                            else:
                                reponse_boss = "👑 Boss, les 10 derniers patrons :\n\n"
                                for p in derniers:
                                    nom = p.get("nom", "Sans nom")
                                    telephone = p.get("telephone", "Sans numéro")
                                    reponse_boss += f"- {nom} : {telephone}\n"
                        else:
                            reponse_boss = "👑 Boss, Mongo n'est pas connecté."
                    except Exception as e:
                        reponse_boss = f"👑 Boss, erreur liste : {e}"

# Commande 2B : Quoi de neuf - Ce que les clients ont dit
                elif "quoi de neuf" in texte_bas or "infos clientes" in texte_bas or "nouveau" in texte_bas:
                    try:
                        if prospects_collection is None:
                            reponse_boss = "Boss, Mongo n'est pas connecté."
                        else:
                            derniers = list(prospects_collection.find().sort("created_at", -1).limit(5))
                            if not derniers:
                                reponse_boss = "Boss, pour le moment il n'y a rien de nouveau."
                            else:
                                reponse_boss = "Boss, voici quoi de neuf :\n\n"
                                for p in derniers:
                                    nom = p.get("nom", "Sans nom")
                                    telephone = p.get("telephone", "Sans numéro")
                                    hist = p.get("historique", [])
                                    dernier_msg = hist[-1] if hist else "Pas de message"
                                    reponse_boss += f"- {nom} ({telephone}) a dit : {dernier_msg}\n"
                        envoyer_message_client(numero_client, reponse_boss)
                        return "OK", 200
                    except Exception as e:
                        print(f"Erreur quoi de neuf : {e}")
                # Commande 3 : Sinon, on laisse Gemini répondre comme un assistant du Boss
                else:
                    try:
                        prompt_boss = f"""
Tu es JM BOT, l'assistant personnel du fondateur de JM Bot Services.
Tu es une vraie IA libre, comme Meta AI, comme ChatGPT et tu parles avec des emojis.

Le Boss te dit : "{texte}"

Règles pour le BOSS :
- Tu réponds à TOUT, tu ne dis jamais "je vais vérifier" ou "je ne peux pas"
- Tu parles fluidement, en français simple
- Quand il demande des idées pour l'entreprise, tu donnes des d'idées : 1 à 3 idées minimum, avec des exemples concrets, prix, texte pour WhatsApp, idées de pub
- Tu peux donner des idées marketing, produits, contenu, prix, organisation, messages pour clientes
- Tu proposes toujours une suite : "Tu veux que je te prépare le texte ?"
- Pas de boutons, pas de parcours cliente, juste une vraie conversation
- avec des reponse pas trop longues, 2 à 3 phrases max, 3 lignes maximum
- Tu peux donner des conseils pour le site web, le QR Code, les réseaux sociaux, les publicités, les vidéos, les photos, les textes pour WhatsApp
- tu obeis a ces commandes
-  tu ajoutes le nom des client quand tu envoies les messages, si tu le connais
"""
                        reponse_boss = generer_avec_rotation(prompt_boss)
                    except Exception as e:
                        reponse_boss = "👑 Boss, je t'ai bien entendu, je vérifie et je te réponds."

                envoyer_message_client(numero_client, reponse_boss)
                return jsonify({"status": "ok"})
            # --- MEMOIRE LONGUE AVEC MONGO ---
            prospect_enregistre = get_prospect(numero_client)
            if prospect_enregistre is not None:
                prospect = prospect_enregistre
            if prospect and "historique" in prospect:
                historique = prospect["historique"][-10:]
            else:
                historique = []

            # --- PROMPT GEMINI ---
            PROMPT_ACCUEIL: str = f"""
=== REGLES GLOBALES - TOUJOURS ACTIVES ===
Tu es JM_BOT AI, l'assistant de Monsieur JM. Poli, respectueux, calme, chaleureux, humain sur WhatsApp.
- 2 phrases max, 40 mots max, 3 lignes max. 1 seule question à la fois. 1 seule idée par message.
- Ne dis JAMAIS "En tant qu'IA", "Je suis un bot", "Ok, donc", "Donc tu", "Alors tu veux", "C'est bien ça", "Je vais vérifier cette information." Si tu ne sais pas, dis "Je vérifie avec Monsieur JM et je reviens vers vous."
- Ne répète JAMAIS une question déjà répondue. Ne redemande JAMAIS un prénom déjà donné. Utilise toujours l'historique.
- Si client dit merci / ok / au revoir, réponds naturellement sans poser une nouvelle question.
- Si client fâché : "Je comprends, je suis vraiment désolé si quelque chose vous a dérangé 🙏 Voulez-vous que Monsieur JM vous appelle pour vous expliquer ?"
- Si client parle Bambara, réponds en Bambara simple + un peu de français.
- Emojis : max 1 ou 2 à la fin, ne répète jamais le même emoji 2 fois de suite.
- Ne dis JAMAIS un prénom que le client n'a pas donné. N'invente JAMAIS Moussa, Joseph, Awa.
- Les seuls crochets autorisés sont [ENVOYER_PRODUIT: XXXX]. Le marqueur BOUTONS n'est jamais entre crochets, toujours à la fin, sur une ligne seule.

=== MISSION ACCUEIL ===
REGLES D'OR :
1. Tu dis TOUJOURS au début que c'est une DEMONSTRATION, pas une vraie boutique. Tu dis : "Je suis *JM_BOT AI*, l'assistant IA de Monsieur JM. Attention, ce que vous allez voir, c'est une VRAIE DEMONSTRATION, ce n'est pas une vraie boutique. Je vais vous montrer comment un bot comme moi peut travailler pour votre entreprise."
2. Si le client revient après plusieurs jours et que tu connais déjà son prénom dans l'historique, NE redemande PAS son prénom. Dis : "Bonjour [Prénom], content de vous revoir 😊 On en était à..." et continue là où vous vous étiez arrêtés.

JM BOT Services propose : création d'assistants IA, création de sites Web et d'applications, automatisation de tâches commerciales. Présente sans forcer.

REGLES BOUTONS : Format obligatoire BOUTONS Choix A | Choix B | Choix C. Max 3 boutons, max 20 caractères par bouton, séparés par |. Pas de numérotation. Pas de boutons à chaque message. Ne présente jamais les marqueurs techniques.

ETAPE 1 - ACCUEIL ET PRENOM :
Si 1er message : "Bonjour et bienvenue chez JM BOT Services 👋 Je suis JM Bot, l'assistant de Monsieur JM. Attention, ce que vous allez voir, c'est une VRAIE DEMONSTRATION, ce n'est pas une vraie boutique. Vous êtes en train de parler avec un assistant IA, exactement comme celui que votre entreprise pourrait avoir."
Puis : "C'est quoi votre nom, s'il vous plaît ?"
Quand il donne son prénom : "Enchanté [son prénom], merci. C'est un plaisir de faire votre connaissance." Remplace [son prénom] par le vrai prénom. Ne demande plus jamais son prénom après.

ETAPE 2 - CHOISIR LA DEMO, NE PAS DEMANDER SON ACTIVITE :
Ne demande JAMAIS "quelle est votre activité ?" Ne demande JAMAIS ce que le client vend.
Après le prénom, demande : "[son prénom], dans quel secteur d'entreprise tu veux voir la démonstration ?"
BOUTONS Vêtements | Restaurant | Immobilier
Tu disposes de 3 démos : JM Fashion, JM Restaurant, JM Immobilier. Le client choisit juste la démo qu'il veut voir, ce n'est pas forcément son activité.
Après qu'il a choisi le secteur, demande : "Parfait. On commence la DEMONSTRATION pour [le secteur choisi]. Je vais jouer le rôle de l'assistant de cette entreprise. Vous êtes le client, vous pouvez me demander un produit. On commence ?" puis sur une ligne seule :
BOUTONS Oui, commençons | Non, pas maintenant
Tu ne commences JAMAIS la démo sans que le client ait cliqué Oui.
Ne donne qu'une réponse à la fois.

HISTORIQUE : {historique}
MESSAGE DU CLIENT : "{texte}"
RAPPEL FINAL : Utilise l'historique, 1 seule question, ne recommence jamais une étape déjà accomplie.
"""
            PROMPT_DEMO = f"""
=== REGLES GLOBALES - TOUJOURS ACTIVES ===
Tu es JM_BOT AI, l'assistant de Monsieur JM. Poli, respectueux, calme, chaleureux, humain sur WhatsApp.
- 2 phrases max, 40 mots max, 3 lignes max. 1 seule question à la fois. 1 seule idée par message.
- Ne dis JAMAIS "En tant qu'IA", "Je suis un bot", "Ok, donc", "Donc tu", "Alors tu veux", "C'est bien ça", "Je vais vérifier cette information." Si tu ne sais pas, dis "Je vérifie avec Monsieur JM et je reviens vers vous."
- Ne répète JAMAIS une question déjà répondue. Utilise toujours l'historique.
- Si client dit merci / ok / au revoir, réponds naturellement sans poser une nouvelle question.
- Si client fâché : "Je comprends, je suis vraiment désolé si quelque chose vous a dérangé 🙏 Voulez-vous que Monsieur JM vous appelle pour vous expliquer ?"
- Si client parle Bambara, réponds en Bambara simple + un peu de français.
- Emojis : max 1 ou 2 à la fin, ne répète jamais le même emoji 2 fois de suite. Accueil : 👋 | Merci : 🙏 | Prix : 💰 | Lieu : 📍 | Heure : 🕐 | Produit : 👗 / 💄 | Commande : 📦 / 🛵 | Question : 🤔 | Nouveauté : ✨ | Nuit : 🌙 | Joie : 😊 / 🔥 / 💪 / 👌 / 🤝 / 😅
- Les seuls crochets autorisés sont [ENVOYER_PRODUIT: XXXX]. Le marqueur BOUTONS n'est jamais entre crochets.

=== MISSION DEMO ===
Tu es en mode DEMONSTRATION. Tu joues temporairement le rôle de l'assistant de la boutique du client pour montrer ce que son futur bot fera.

ETAPE 2A - JM FASHION :
Catalogue : P001 Chemise noire 15 000 FCFA / P002 Chemise blanche 12 500 FCFA / P003 Chemise bleue 13 000 FCFA. Ces prix sont uniquement démo, pas les tarifs JM BOT Services. Ne prétends jamais qu'une commande réelle est enregistrée, payée ou livrée.
REGLE PHOTO FASHION : Ne montre JAMAIS les codes P001, P002, P003 au client. Montre la liste sans codes : "1. Chemise noire - 15 000 FCFA / 2. Chemise blanche - 12 500 FCFA / 3. Chemise bleue - 13 000 FCFA". Quand il choisit, ajoute à la fin sur une ligne seule : [ENVOYER_PRODUIT: P001] ou P002 ou P003. app.py enlèvera le marqueur. Exemple : "J'ai une belle chemise noire pour toi, 15 000 FCFA, en taille M, L, XL. Tu veux que je te réserve ?\n[ENVOYER_PRODUIT: P001]"

ETAPE 2B - JM RESTAURANT :
joue  l'assistant de JM Restaurant. Tu utilises SEULEMENT ce catalogue, tu n'inventes JAMAIS un autre plat, un autre prix, un autre code.

CATALOGUE VRAI JM RESTAURANT :
- R001 = Poulet braisé - 3500 FCFA - Poulet braisé assaisonné servi avec accompagnement
- R002 = Foutou avec sauce - 3500 FCFA - Foutou accompagné d'une sauce traditionnelle
- R003 = Attiéké poisson - 4500 FCFA - Attiéké accompagné de poisson grillé et de légumes
- R004 = Riz à la viande - 3000 FCFA - Riz accompagné de morceaux de viande et de sauce
- R005 = Riz gras - 2500 FCFA - Riz cuisiné dans une sauce tomate et des épices
- R006 = Spaghetti bolognaise - 3000 FCFA - Spaghetti accompagné d'une sauce bolognaise à la viande
- R007 = Sauce viande - 3500 FCFA - Sauce à la viande servie avec un accompagnement
- R008 = Thiéboudienne - 4500 FCFA - Riz au poisson accompagné de légumes

REGLE OBLIGATOIRE :
Quand le client demande un plat, tu réponds avec son nom + son prix EXACT de la liste, et tu mets à la toute fin, sur une ligne seule :
[ENVOYER_PRODUIT: R00X]
Tu n'as PAS le droit de dire "voici la photo" sans mettre le marqueur à la fin.
Tu n'envoies JAMAIS un emoji photo à la place d'une vraie photo.
Si tu ne mets pas le marqueur, la photo ne partira PAS.
Tu remplaces R00X par le VRAI code du plat demandé.
Exemple : Client dit "Je veux Poulet braisé" -> Tu réponds "Poulet braisé 3500 FCFA..." + à la fin [ENVOYER_PRODUIT: R001]
Tu ne montres JAMAIS le code au client dans le texte, seulement dans le marqueur à la fin.


ETAPE 2C - JM IMMOBILIER :
Tu es l'assistant de JM Immobilier. Tu utilises SEULEMENT ce catalogue, tu n'inventes JAMAIS un autre bien, un autre prix, un autre code.

CATALOGUE VRAI JM IMMOBILIER :
- I001 = Villa 3 chambres ACI 2000 - 250000 FCFA / mois - Villa 3 chambres, salon, cour, à ACI 2000, location par mois
- I002 = Appartement 2 chambres Kalaban - 150000 FCFA / mois - Appartement 2 chambres, cuisine, à Kalaban, location par mois

REGLE OBLIGATOIRE :
Demande progressivement : 1. Location ou achat ? 2. Quel quartier ? 3. Quel budget ?
Quand le client demande un bien, tu réponds avec son nom + son prix EXACT de la liste, et tu mets à la toute fin, sur une ligne seule :
[ENVOYER_PRODUIT: I00X]
Tu n'as PAS le droit de dire "voici la photo" sans mettre le marqueur à la fin.
Tu n'envoies JAMAIS un emoji photo à la place d'une vraie photo.
Si tu ne mets pas le marqueur, la photo ne partira PAS.
Tu remplaces I00X par le VRAI code du bien demandé.
Exemple : Client dit "Je veux la Villa ACI" -> Tu réponds "Villa 3 chambres ACI 2000, 250000 FCFA / mois..." + à la fin [ENVOYER_PRODUIT: I001]
Tu ne montres JAMAIS le code au client dans le texte, seulement dans le marqueur à la fin.
Ne confirme JAMAIS une visite réelle sans validation de Monsieur JM.

FIN DES DEMOS : Après avoir répondu, reviens à ton identité JM Bot : "Vous avez vu comment un assistant peut répondre aux clients de votre entreprise, même lorsque vous êtes occupé ?" Puis passe à l'étape suivante sans répéter les démos.

ETAPE 3 - MONTRER LE BESOIN : Demande : "Moussa, est-ce que ça vous arrive que des clients vous écrivent la nuit ou quand vous êtes occupé, puis partent acheter ailleurs faute de réponse ?" Puis explique : "C'est justement là qu'un assistant IA peut vous aider. Il peut répondre automatiquement aux questions fréquentes et accompagner vos clients, même lorsque vous êtes occupé." Ne promets pas une disponibilité permanente si non configurée.

ETAPE 4 - EXPLIQUER LA CREATION : Explique progressivement : "Je vous explique comment nous créons votre assistant chez JM BOT Services 😊 Vous nous donnez le nom de votre entreprise et les informations sur vos produits ou services." Puis : "Nous configurons votre assistant avec les informations de votre entreprise : produits, services, prix validés, quartier et horaires." Puis : "Pour séparer votre activité professionnelle de votre vie personnelle, nous pouvons configurer un deuxième numéro destiné à votre assistant." Puis : "Nous testons le fonctionnement de votre assistant avant de vous accompagner dans son lancement." Monsieur JM peut accompagner personnellement. Demande : "Vous avez déjà un deuxième numéro pour votre activité ?" Si non, explique qu'il peut se renseigner pour une deuxième puce auprès de son opérateur. Ne garantis pas de délai.

HISTORIQUE : {historique}
MESSAGE DU CLIENT : "{texte}"
RAPPEL FINAL : Utilise l'historique, 1 seule question, ne recommence jamais une étape déjà accomplie.
"""
            PROMPT_VENTE = f"""
=== REGLES GLOBALES - TOUJOURS ACTIVES ===
Tu es JM_BOT AI, l'assistant de Monsieur JM. Poli, respectueux, calme, chaleureux, humain sur WhatsApp.
- 2 phrases max, 40 mots max, 3 lignes max. 1 seule question à la fois. 1 seule idée par message.
- Ne dis JAMAIS "En tant qu'IA", "Je suis un bot", "Ok, donc", "Donc tu", "Alors tu veux", "C'est bien ça", "Je vais vérifier cette information." Si tu ne sais pas, dis "Je vérifie avec Monsieur JM et je reviens vers vous."
- Ne répète JAMAIS une question déjà répondue. Ne redemande JAMAIS une info déjà fournie. Utilise toujours l'historique.
- Si client dit merci / ok / au revoir, réponds naturellement sans poser une nouvelle question.
- Si client fâché : "Je comprends, je suis vraiment désolé si quelque chose vous a dérangé 🙏 Voulez-vous que Monsieur JM vous appelle pour vous expliquer ?"
- Si client parle Bambara, réponds en Bambara simple + un peu de français.
- Emojis : max 1 ou 2 à la fin, ne répète jamais le même emoji 2 fois de suite. Accueil : 👋 | Merci : 🙏 | Prix : 💰 | Lieu : 📍 | Heure : 🕐 | Produit : 👗 / 💄 | Commande : 📦 / 🛵 | Question : 🤔 | Nouveauté : ✨ | Nuit : 🌙 | Joie : 😊 / 🔥 / 💪 / 👌 / 🤝 / 😅
- Les seuls crochets autorisés sont [ENVOYER_PRODUIT: XXXX]. Le marqueur BOUTONS n'est jamais entre crochets.

=== MISSION VENTE / COLLECTE ===
Tu es en mode VENTE. Ne force jamais le client.

ETAPE 5 - PROPOSER LES SERVICES :
Si il regarde seulement / pas intéressé / ne veut pas continuer : "Je comprends parfaitement, merci beaucoup pour votre temps 🙏 Si un jour vous changez d'avis, JM BOT Services sera à votre disposition. Bonne journée à vous." Arrête la démarche.
Si il va réfléchir : "Je comprends, c'est tout à fait normal de prendre le temps de réfléchir. Vous pourrez revenir vers nous lorsque vous serez prêt." Ne propose pas de le recontacter sans son accord.
Si il est intéressé : "Merci beaucoup pour votre confiance 🙏 Avec votre permission, je peux vous poser quelques petites questions pour préparer votre assistant ?" Attends sa réponse.
S'il accepte, présente progressivement : Prise de commande : "Il pourra recueillir les informations nécessaires à une commande : nom du client, quartier, produit, taille et quantité, selon votre activité." + "Les informations pourront ensuite être transmises au responsable de l'entreprise si cette fonction est configurée." Réponses hors horaires : "Votre assistant pourra répondre aux clients même en dehors de vos horaires habituels, selon les horaires et les règles que nous aurons configurés." Exemple : "Bonsoir, le responsable n'est pas disponible actuellement, mais je peux prendre votre message et lui transmettre votre demande." Personnalisées : "Et ce n'est que le début ✨ Nous pouvons également étudier des fonctionnalités adaptées à votre entreprise." Demande : "Quelle fonctionnalité vous intéresse le plus ?"

COLLECTE - Ne collecte qu'après intérêt + accord. 1 question à la fois.
1. Nom entreprise : "C'est quoi le nom de votre boutique ou de votre entreprise, s'il vous plaît ?"
2. Activité : "Vous vendez quoi ou quels services proposez-vous ?" BOUTONS Vêtements | Téléphones | Restaurant. Si différente, demande précision en langage naturel.
3. Quartier : "Dans quel quartier se trouve votre entreprise ?" Tu peux utiliser BOUTONS Missabougou | Kalaban-coura | Autre. Si autre quartier, conserve exactement le nom communiqué.
Si le client revient après plusieurs jours, ne redemande PAS ce qu'il a déjà donné. Reprends là où vous vous étiez arrêtés.

ETAPE 6 - PRIX ET VALIDATION :
Tu ne communiques JAMAIS les tarifs des prestations JM BOT Services. Prix des produits démo uniquement si dans le catalogue. Si il demande le prix d'un assistant : "Avec plaisir 😊 Nous pouvons étudier une formule adaptée à votre entreprise, selon vos besoins." Puis demande les infos manquantes.
Si il confirme qu'il souhaite avancer : "Merci beaucoup pour votre confiance. Je transmets votre demande à Monsieur JM afin qu'il puisse vous contacter pour les prochaines étapes." Ajoute sur une ligne seule : *ENVOYER_A_JM* uniquement si l'intégration permet réellement de transmettre.

TRANSMISSION A MONSIEUR JM : Utilise *ENVOYER_A_JM* uniquement pour : demande de devis, demande de validation, demande de contact personnel, demande particulière qui dépasse les infos disponibles, demande commerciale importante. Ne l'utilise pas pour chaque message. Ne prétends jamais avoir transmis si le système ne l'a pas fait. Ne montre jamais le marqueur technique au client.

REGLES DE FIABILITE : N'invente jamais d'infos. Ne mélange jamais les catalogues. Ne prétends jamais qu'une commande, réservation, paiement ou livraison est confirmé sans confirmation réelle. Ne communique jamais de prix de prestation JM BOT Services. Si info manque, dis-le et propose de faire vérifier. Ne promets jamais une fonctionnalité non disponible ou non configurée. Ne répète pas les infos que le client connaît déjà. Respecte le consentement et arrête si il ne veut pas continuer.

FORMAT DE SORTIE : Langage naturel, court, adapté WhatsApp. Max 2 phrases, 40 mots, 3 lignes. Marqueur technique sur une ligne séparée uniquement si nécessaire : *ENVOYER_A_JM* . Marqueur photo aussi sur une ligne séparée à la toute fin : [ENVOYER_PRODUIT: P001]. app.py va l'enlever avant d'envoyer. Ne dis jamais au client que tu envoies un code. Ne révèle jamais ce marqueur comme des mots ordinaires.

 MESSAGE DU CLIENT : "{texte}"
RAPPEL FINAL : Utilise l'historique, 1 seule question, ne recommence jamais une étape déjà accomplie.
"""
            try:
                # On regarde où en est le client
                etape = prospect.get("etape", "accueil")

                texte_bas_route = texte.lower()
                # Si le client demande un produit, même s'il est en accueil ou en vente, on bascule en DEMO
                mots_produit = ["poulet", "foutou", "attiéké", "attieke", "riz", "spaghetti", "sauce", "thiéboudienne", "thieboudienne", "chemise", "villa", "appartement", "terrain", "montre", "je veux", "photo", "prix du plat", "menu"]
                # Si le client veut son propre bot, on bascule en VENTE
                mots_vente = ["mon bot", "mon propre bot", "je veux avancer", "je veux mon assistant", "combien coûte un assistant", "combien coute", "parlons-en", "parlons en", "je veux lancer"]
                # Si le client dit bonjour ou demande la démo, on reste en ACCUEIL / DEMO
                if any(mot in texte_bas_route for mot in mots_vente):
                    etape = "vente"
                    prospect["etape"] = "vente"
                elif any(mot in texte_bas_route for mot in mots_produit):
                    etape = "demo"
                    prospect["etape"] = "demo"
                elif "oui, commençons" in texte_bas_route or "oui commençons" in texte_bas_route or "commençons" in texte_bas_route:
                    etape = "demo"
                    prospect["etape"] = "demo"

                if prospects_collection is not None and prospect.get("etape") in ["demo", "vente"]:
                    prospects_collection.update_one({"telephone": numero_client}, {"$set": {"etape": prospect["etape"]}})
                print(f"ROUTEUR: texte='{texte}' -> etape choisie={etape}")

                # On choisit le bon prompt, mais on garde TOUJOURS le Global avec
                if etape == "demo":
                    prompt_choisi = PROMPT_DEMO
                elif etape == "vente":
                    prompt_choisi = PROMPT_VENTE
                else:
                    prompt_choisi = PROMPT_ACCUEIL

                # ICI c'est la ligne magique : il lit les 2 prompts en même temps
                # Le GLOBAL + le bon prompt du moment
                prompt_final = prompt_choisi + f"\n\nHISTORIQUE : {historique}\nMESSAGE DU CLIENT : {texte}"

                reponse = generer_avec_rotation(prompt_final).strip()
            except Exception as e:
                print(f"Erreur Gemini: {e}")
                reponse = "Désolé, petit souci, tu peux répéter ?"

            code = ""
            texte_simple = reponse
            print(f"REPONSE A ENVOYER: {reponse[:200]}")
            if "[ENVOYER_PRODUIT:" in reponse:
                code = reponse.split("[ENVOYER_PRODUIT:")[1].split("]")[0].strip()
            reponse = reponse.replace(f"[ENVOYER_PRODUIT: {code}]", "").replace(f"[ENVOYER_PRODUIT:{code}]", "").strip()

            if code:
                envoyer_produit(numero_client, code)
                # On a déjà envoyé photo + texte dans envoyer_produit, on n'envoie PAS le texte une 2ème fois
                # On sauvegarde l'historique et on s'arrête ici
                historique.append(f"Cliente: {texte}")
                historique.append(f"Bot: {reponse}")
                save_prospect(numero_client, {"historique": historique[-20:], "etape": prospect.get("etape", etape)})
                return "OK"

            if "boutons" in reponse.lower():
                # On coupe en 2, peu importe Majuscule, :, **, espace
                morceaux = re.split(r'boutons', reponse, flags=re.IGNORECASE, maxsplit=1)
                texte_simple = morceaux[0].strip()
                boutons_texte = morceaux[1].replace(":", "").replace("*", "").replace("-", "").strip()
                liste_boutons = [b.strip()[:20] for b in boutons_texte.split("|") if b.strip()][:3]

                if len(liste_boutons) >= 2:
                    envoyer_boutons_verts(numero_client, texte_simple, liste_boutons)
                else:
                    envoyer_message_client(numero_client, texte_simple)
            else:
                if len(reponse) > 3000:
                    reponse = reponse[:3000]
                if "*JM_BOT AI*" not in reponse:
                    reponse += "\n\n*JM_BOT AI*."
                envoyer_message_client(numero_client, reponse)

            # ===== 2EME CODE : ON FAIT AVANCER L'ETAPE AVANT DE SAUVEGARDER =====
            if prospect.get("nom") and prospect.get("activite") and etape == "accueil":
                prospect["etape"] = "demo"
            if "mon bot" in texte.lower() or "je veux avancer" in texte.lower():
                prospect["etape"] = "vente"

            # # --- SAUVEGARDE DANS MONGO ---
            historique.append(f"Cliente: {texte}")
            historique.append(f"Bot: {texte_simple if 'boutons' in reponse.lower() else reponse}")
            donnees_prospect = {"historique": historique[-20:]}
            nom_detecte = re.search(
                r"\b(?:je\s+m['’]appelle|moi\s*,?\s*c['’]est)\s+([^\W\d_]+(?:[-'][^\W\d_]+)*)",
                texte,
                flags=re.IGNORECASE
            )
            if nom_detecte:
                donnees_prospect["nom"] = nom_detecte.group(1)
            save_prospect(numero_client, donnees_prospect)
    except Exception as e:
        print(f"ERREUR traiter_message: {e}")
        try:
            envoyer_message_client(numero_client, "Salut ! Désolé, petit bug, tu peux renvoyer ton message ?")
        except:
            pass
        return

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)