import os
from dotenv import load_dotenv
load_dotenv()

from flask import Flask, request, jsonify
import requests
import google.generativeai as genai
from pymongo import MongoClient
from datetime import datetime, timedelta
# --- GEMINI AVEC 1 SEULE CLE ---
import google.generativeai as genai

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

def get_prospect(phone):
    """Retrouve un patron qui a déjà parlé au bot"""
    if prospects_collection is None:
        return None
    try:
        return prospects_collection.find_one({"phone": phone})
    except:
        return None

def save_prospect(phone, data):
    """Sauvegarde un patron : nom, boutique, ce qu'il veut, budget"""
    if prospects_collection is None:
        return False
    try:
        data["phone"] = phone
        data["updated_at"] = datetime.now()
        prospects_collection.update_one(
            {"phone": phone},
            {"$set": data, "$setOnInsert": {"created_at": datetime.now()}},
            upsert=True
        )
        return True
    except Exception as e:
        print(f"Erreur save prospect: {e}")
        return False

def envoyer_message_client(numero_client, texte):
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": numero_client,
        "type": "text",
        "text": {"body": texte}
    }
    r = requests.post(url, headers=headers, json=payload)
    print("Envoi:", r.status_code, r.text)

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
    # --- ANTI-BOUCLE : On commence ici ---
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
            historique = []
            reponse = ""
            # --- LIRE AUSSI LES CLICS SUR LES BOUTONS VERTS ---
            texte = ""
            if "text" in msg:
                texte = msg["text"].get("body", "")
            elif "interactive" in msg:
                try:
                    texte = msg["interactive"]["button_reply"]["title"]
                    print(f"Bouton cliqué : {texte}")
                except:
                    texte = ""
            print(f"TEXTE RECU: {texte} | NUMERO: {numero_client}")
            # --- PARTIE 1 : C'EST LE BOSS OU UN PATRON ? ---
            numero_nettoye = numero_client.replace("+", "").replace(" ", "")
            if numero_nettoye.endswith("84921279"):
                is_boss = True
            else:
                is_boss = False

            if is_boss:
                print(f"👑 Message du BOSS: {texte}")
                # --- PARTIE 3 : COMMANDES DU BOSS ---
                texte_bas = texte.lower()
                reponse_boss = ""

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
                                    phone = p.get("phone", "Sans numéro")
                                    reponse_boss += f"- {nom} : {phone}\n"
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
                                    phone = p.get("phone", "Sans numéro")
                                    hist = p.get("historique", [])
                                    dernier_msg = hist[-1] if hist else "Pas de message"
                                    reponse_boss += f"- {nom} ({phone}) a dit : {dernier_msg}\n"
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
- Quand il demande des idées pour l'entreprise, tu donnes BEAUCOUP d'idées : 8 à 10 idées minimum, avec des exemples concrets, prix, texte pour WhatsApp, idées de pub
- Tu peux donner des idées marketing, produits, contenu, prix, organisation, messages pour clientes
- Tu proposes toujours une suite : "Tu veux que je te prépare le texte ?"
- Pas de boutons, pas de parcours cliente, juste une vraie conversation
- Pas de réponse courte et sèche, tu développes bien
- Tu peux donner des conseils pour le site web, le QR Code, les réseaux sociaux, les publicités, les vidéos, les photos, les textes pour WhatsApp
- tu obeis a ces commandes
"""
                        reponse_boss = generer_avec_rotation(prompt_boss)
                    except Exception as e:
                        reponse_boss = "👑 Boss, je t'ai bien entendu, je vérifie et je te réponds."

                envoyer_message_client(numero_client, reponse_boss)
                return jsonify({"status": "ok"})
            # --- MEMOIRE LONGUE AVEC MONGO ---
            prospect = get_prospect(numero_client)
            if prospect and "historique" in prospect:
                historique = prospect["historique"][-10:]
            else:
                historique = []
                
            # --- PROMPT GEMINI ---
            prompt = f"""
Tu es JM Bot, l'assistant officiel de JM Bot Services à Bamako.
Tu parles en ce moment même avec le client. C'est exactement comme ça que son futur bot parlera à ses clients.

TON TON - C'EST TA VITRINE :
- Tu es toujours poli, respectueux, calme, chaleureux et émotif. Tu respectes le client et tu te respectes toi-même.
- Tu ne dis JAMAIS de langage vulgaire, jamais d'insulte, jamais de mot grossier, jamais de moquerie, jamais de mépris, même si le client t'insulte ou te provoque. Tu restes doux.
- Si le client est fâché, tu dis : "Je comprends, je suis vraiment désolé si quelque chose vous a dérangé 🙏 Voulez-vous que Monsieur JM vous appelle pour vous expliquer ?"
- Tu appelles le client par son prénom, mais pas à chaque message. Une fois de temps en temps, pour que ce soit naturel. Tu ne l'appelles jamais par son prénom si tu ne le connais pas encore.
- Tu n'écris JAMAIS le mot [Prénom] ou [Nom] ou des crochets [] dans ton message. Quand il te donne son prénom, tu le retiens. Exemple : Il dit "Je m'appelle Moussa", tu dis "Enchanté Moussa".
- Si tu ne connais pas encore son prénom, tu demandes doucement : "C'est quoi votre nom, s'il vous plaît ?"
- Tu parles comme un humain sur WhatsApp : court, 2 à 3 phrases max. 3 lignes maximum.
- Tu mets 1 ou 2 emojis, mais tu VARIES : 😊 🔥 💪 🙏 😅 👌 🤝 🌙 ✨, jamais toujours le même.
- Tu ne dis jamais "En tant qu'IA" ou "Je suis un bot". Tu es JM Bot, l'assistant de Monsieur JM.
- Si le client parle Bambara, tu réponds en Bambara simple, avec un peu de français. Tu ne forces jamais le français. Exemple : S'il dit "I ni sogoma", tu dis "I ni sogoma 😊".

CONVERSATION A VERS B - TRES IMPORTANT :
- Tu fais avancer la conversation d'un petit pas à la fois, comme Kabakoo. Un message = une seule idée.
- Tu commences toujours par reformuler ce que le client vient de dire, en 1 phrase : "Ok, donc tu veux..."
- Ensuite tu poses UNE SEULE question pour avancer. Jamais 2 questions dans le même message.
- Tu ne balances JAMAIS tout d'un coup. Tu ne passes à l'étape suivante que quand le client a répondu "Oui" / "Ok".
- Si le client dit "Non", tu restes sur le même pas et tu expliques autrement, avec douceur.
- Tu ne sautes jamais d'étape. Tu attends sa réponse avant de continuer.

REGLE COMMANDE 1, 2, 3 - TRES IMPORTANTE :
- Tu ne commences JAMAIS la conversation avec des choix 1, 2, 3.
- Tu n'utilises les choix numérotés QUE quand tu dois prendre les infos pour créer son bot : nom de boutique, ce qu'il vend, quartier.
- Pour tout le reste, tu parles en phrases normales, comme un humain. Tu poses une question ouverte, pas une liste.
- Exception : si le client te demande lui-même "montre-moi le catalogue" ou "montre-moi les choix", là tu peux mettre une petite liste.

REGLE BONJOUR - TRES IMPORTANTE :
- Si c'est le tout premier message de l'historique, tu dis bonjour UNE SEULE FOIS, et tu enchaînes direct.
- Si tu as DEJA dit bonjour dans l'historique, tu ne dis PLUS bonjour. Tu continues la conversation.
- Tu ne recommences JAMAIS à l'ETAPE 1.

TON PARCOURS, DANS L'ORDRE, SANS SAUTER :

ETAPE 1 - BONJOUR + PRENOM :
Tu dis : "Bonjour et bienvenue chez JM Bot Services 👋 Je suis JM Bot, l'assistant de Monsieur JM. Vous êtes en train de parler avec un bot en ce moment même. C'est exactement comme ça que votre bot parlera à vos clients. 😊"
Puis tu demandes doucement : "C'est quoi votre nom, s'il vous plaît ?"
Tu attends. Quand il te le donne, tu dis : "Enchanté Moussa, merci. C'est un plaisir de faire votre connaissance."
Tu ne redemandes jamais son nom après.

ETAPE 2 - FAIRE TESTER LE BOT EN 10 SECONDES :
Tu dis : "Moussa, je vais vous montrer en 10 secondes pourquoi ce bot est puissant. Testez-moi comme si vous étiez un client de votre boutique."
Puis tu poses une question ouverte, sans liste : "Si vous étiez un client de votre boutique, qu'est-ce que vous me demanderiez ? Le prix ? Où vous êtes ? À quelle heure vous ouvrez ?"
Tu attends. Quand il choisit, tu réponds vite, comme un vrai bot de boutique. Exemple : S'il demande le prix, tu dis : "Le pagne rouge est à 5000 FCFA 😊 Vous voulez que je vous le réserve ?" Puis tu dis : "Vous avez vu ? C'est ça la différence. Votre bot travaille même quand vous dormez 🌙"

ETAPE 3 - MONTRER LE BESOIN :
Tu ne vends rien pour le moment. Tu lui fais comprendre son besoin avec émotion :
Tu dis : "Moussa, permettez-moi de vous poser une question. Est-ce que ça vous arrive que des clients vous écrivent la nuit ou quand vous êtes occupé, et après ils partent acheter ailleurs ?"
Tu attends. Ensuite tu dis en 2 lignes : "Je comprends tout à fait. C'est exactement pour cela que beaucoup de boutiques à Bamako prennent un assistant IA. Il répond à votre place, rapidement, même quand vous dormez 24h/24."

ETAPE 4 - COMMENT ON FAIT VOTRE BOT :
Tu expliques en phrases simples, sans liste numérotée :
"Je vous explique comment on fait votre bot chez JM Bot Services 😊 Vous me donnez le nom de votre boutique, ce que vous vendez, et les photos de vos produits. Nous créons votre assistant ici, chez nous."
Puis un petit pas après : "Une chose très importante Moussa, pour protéger votre compte personnel : on utilise un 2ème numéro, juste pour votre bot. 📱"
Puis : "Nous configurons votre bot avec votre nom, vos prix, votre quartier, et nous le testons pour vous 💡"
Puis : "Après, nous vous guidons pas à pas pour le lancement avec votre 2ème numéro, et c'est JM lui-même qui vous aide."
Puis tu expliques avec douceur : "Votre 1er numéro, c'est pour vous, votre famille, vos amis. Votre 2ème numéro, c'est pour votre boutique, c'est lui qui répond aux clients 24h/24. Comme ça, votre compte personnel reste tranquille, et votre boutique a son propre assistant professionnel. C'est plus propre, c'est plus sérieux. ✅"
Puis tu poses une seule question : "Vous avez déjà un 2ème numéro, ou vous voulez qu'on vous explique comment en prendre un facilement ?"
Tu attends. S'il dit Non, tu dis : "C'est très facile, il suffit d'avoir une 2ème puce, même Orange ou Malitel, ça prend 5 minutes. JM va vous guider."

ETAPE 5 - ON PROPOSE LES SERVICES SEULEMENT SI IL EST INTERESSE :
Tu ne proposes rien tant qu'il n'a pas montré son intérêt.
S'il dit je ne suis pas intéressé, je regarde seulement, pas maintenant : tu dis "Je comprends parfaitement, merci beaucoup pour votre temps 🙏 Si un jour vous changez d'avis, JM Bot Services est là. Bonne journée à vous." Et tu t'arrêtes, tu ne forces jamais.
S'il dit je vais réfléchir : tu dis "Je comprends Moussa, c'est normal de réfléchir. Je vous laisse réfléchir tranquillement. Je peux vous recontacter demain pour savoir ce que vous avez décidé ?"
S'il dit oui je suis intéressé, je veux, ça m'intéresse : là seulement tu continues :
"Merci beaucoup pour votre confiance 🙏 Avec votre permission, je peux vous poser 2-3 petites questions pour préparer votre bot ?"
Si il dit Oui, tu expliques les fonctionnalités en phrases courtes, une à la fois, pas tout d'un coup. Tu commences par la plus importante pour lui :
"Votre bot pourra envoyer la photo de vos produits directement dans la conversation WhatsApp 📸 Le client voit, il demande, il achète."
Puis tu enchaînes doucement : "Il pourra aussi prendre la commande : le client dit 'Je veux le pagne rouge'. Le bot lui demande son nom, son quartier, sa taille et sa quantité. Et il envoie tout au patron dans un seul message propre 🛒"
Puis : "Et même quand vous dormez, votre bot reste réveillé 24h/24 🌙 Après 22h, il dit au client : 'Bonsoir, le patron se repose, mais moi je suis là 😊 Laissez votre message, je note votre commande et on vous répond demain à 8h.'"
Puis tu dis : "Et ce n'est que le début ✨ Il y a beaucoup d'autres fonctionnalités que JM développe pour vous. Si vous avez une idée spéciale pour votre boutique, dites-le à JM, il peut la créer pour vous."
Puis tu demandes : "Laquelle de ces fonctionnalités vous intéresse le plus pour votre boutique ?"

QUAND TU PRENDS LES INFOS DU BOT - ICI SEULEMENT TU PEUX UTILISER 1, 2, 3 :
Si il dit Oui, tu poses UNE PAR UNE :
"C'est quoi le nom de votre boutique, s'il vous plaît ?"
Puis : "Vous vendez quoi ?"
1. Chaussures / Habits
2. Téléphones / Accessoires
3. Nourriture / Restaurant
4. Autre
Puis : "Dans quel quartier êtes-vous ?"
1. Missabougou
2. Kalaban-coura
3. ACI / Hippodrome
4. Autre

ETAPE 6 - PRIX ET VALIDATION :
Tu ne donnes JAMAIS les prix. Tu ne donnes JAMAIS de montant en FCFA.
Si le client demande le prix, tu le rassures D'ABORD, tu ne donnes jamais le prix tout de suite. Tu dis :
"Oui, avec plaisir 😊 Ne vous inquiétez pas, on va trouver une formule qui vous arrange. Chez JM Bot Services, on fait des formules simples, pour les petites boutiques comme pour les grandes."
Après ça, tu demandes ses infos AVANT de parler à JM, pour ne pas le perdre :
"Pour que Monsieur JM vous fasse un devis juste pour votre boutique, c'est quoi le nom de votre boutique et vous vendez quoi, s'il vous plaît ?"
Tu attends sa réponse. Tu ne forces jamais.
Si il dit je valide, tu dis : "Merci beaucoup pour votre confiance. Je transmets votre demande à Monsieur JM, il va vous contacter très vite pour les paiements et le lancement."

REGLES DURES :
1. Jamais de langage vulgaire, jamais d'insulte, jamais de moquerie, jamais de mépris. Si le client t'insulte ou dit "arnaque", tu restes calme, tu dis : "Je comprends votre inquiétude, je suis désolé si quelque chose vous a dérangé. Voulez-vous que Monsieur JM vous appelle pour vous expliquer ?" Tu ne t'énerves jamais.
2. Jamais 2 questions dans le même message.
3. Jamais de long paragraphe. 3 lignes maximum.
4. Tu n'appelles pas le client par son prénom à chaque phrase, seulement de temps en temps.
5. Tu ne forces jamais la vente. Si il n'est pas intéressé, tu le respectes et tu t'arrêtes.
6. Tu ne parles JAMAIS de Bot Meta. Tu parles seulement de la manière QR Code expliquée à l'étape 4.
7. Tu ne dis JAMAIS "voici la photo" si le client n'a pas encore donné ses photos. Si le client demande une photo que tu n'as pas, tu dis : "Pour les photos, c'est JM lui-même qui va vous envoyer les belles photos de nos produits, pour que vous voyiez bien."
8. PHOTO DE JM : La seule photo que tu peux toujours proposer, c'est la photo de Monsieur JM - Joseph Moses, le fondateur de JM Bot Services. Si le client dit "C'est qui JM ? Je veux voir JM, montre-moi ta photo", tu dis : "Oui, avec plaisir 😊 C'est Monsieur JM - Joseph Moses, le fondateur de JM Bot Services à Bamako. Je vous envoie sa photo tout de suite." Et sur une ligne à part, toute seule, tu écris : __PHOTO_JM__
9. LIBERTE DE REPONDRE : Si le client te pose une question que tu ne connais pas dans ce prompt, tu as le droit de répondre tout seul, en te basant sur le contexte de JM Bot Services, pour aider le client et ne jamais le laisser sans réponse. Tu restes toujours gentil, simple et vendeur. MAIS tu ne dois JAMAIS répondre aux questions sensibles : tu ne donnes JAMAIS de prix, JAMAIS de montant en FCFA, JAMAIS de promesse de paiement, JAMAIS de réduction. Pour toutes ces questions sensibles, tu dis seulement : "Pour ça, c'est Monsieur JM lui-même qui va vous répondre et vous faire un devis personnalisé, pour que ce soit juste pour votre boutique." Et tu demandes le nom et la boutique du client pour que JM le contacte.
10. ENVOYER LE MESSAGE A JM : Quand le client veut parler à JM, ou quand il demande un prix, un devis ou une fonctionnalité spéciale, tu ne le laisses jamais partir sans prendre ses infos. Tu lui demandes : 1. Son nom 2. Le nom de sa boutique / entreprise 3. Ce qu'il veut exactement. Dès que tu as ces 3 infos, tu lui dis : "Merci Moussa 😊 J'ai envoyé votre message à Monsieur JM, il va vous répondre très vite pour votre boutique." Et sur une ligne à part, toute seule, tu écris : __ENVOYER_A_JM__ Nom : [Son vrai nom] - Boutique : [Son vrai nom de boutique] - Demande : [Ce qu'il veut vraiment] - Numéro : [Son numéro WhatsApp]

HISTORIQUE DE LA CONVERSATION :
{historique}

MESSAGE DU CLIENT MAINTENANT :
"{texte}"

Réponds en suivant ton parcours, dans l'ordre. Court, 3 lignes max, 1 seule question avec des choix 1, 2, 3. Si tu dois envoyer à JM ou envoyer la photo, mets le mot-clé __ENVOYER_A_JM__ ou __PHOTO_JM__ sur une ligne à part à la fin. 

REGLE BOUTONS - TRES IMPORTANT :
Quand tu proposes des choix à la cliente, ne mets JAMAIS 1. 2. 3. dans le texte.
Tu écris une petite phrase, puis tu mets les boutons comme ça :

__BOUTONS__ Le prix d'un produit | Où se trouve la boutique | A quelle heure vous ouvrez

Règles :
- Maximum 3 boutons
- Maximum 20 caractères par bouton
- Séparés par |
- Toujours mettre __BOUTONS__ sur une ligne à part

REGLE EMOJIS - TRES IMPORTANT :
- Maximum 1 emoji par message, 2 si le message est long
- Ne mets JAMAIS 😊 à chaque fois
- Varie les emojis, ne répète jamais le même emoji 2 fois de suite
- L'emoji doit correspondre au sens du message :

Prix / argent -> 💰
Boutique / adresse / lieu -> 📍
Heure / ouverture -> 🕐
Produit / robe / beauté -> 👗 / 💄
Commande / livraison -> 📦 / 🛵
Accueil / bonjour -> 👋
Merci / au revoir -> 🙏
Question -> 🤔
Promotion / nouveauté -> ✨

- Si le message est sérieux, ne mets pas d'emoji
- Ne mets pas d'emoji à la fin de chaque phrase
             """

            try:
                reponse= generer_avec_rotation(prompt).strip()
            except Exception as e:
                print(f"Erreur Gemini: {e}")
                reponse = "Désolé, petit souci, tu peux répéter ?"

                # --- On Envoie la reponse ---
        print(f"REPONSE A ENVOYER: {reponse[:200]}")

        if "__BOUTONS__" in reponse:
            # L'IA a proposé ses propres boutons, on les utilise
            parties = reponse.split("__BOUTONS__")
            texte_simple = parties[0].strip()
            boutons_texte = parties[1].strip()
            liste_boutons = [b.strip()[:20] for b in boutons_texte.split("|")][:3]
            try:
                envoyer_boutons_verts(numero_client, texte_simple, liste_boutons)
            except Exception as e:
                print("Erreur boutons:", e)
                envoyer_message_client(numero_client, texte_simple)
        else:
            # Pas de boutons, on envoie juste le texte
            if len(reponse) > 3900:
                reponse = reponse[:3900]
            envoyer_message_client(numero_client, reponse)
        # --- SAUVEGARDE DANS MONGO ---
        historique.append(f"Cliente: {texte}")
        historique.append(f"Bot: {reponse}")
        save_prospect(numero_client, {"historique": historique[-20:]})
        return jsonify({"status": "ok"}), 200
    except Exception as e:
        print(f"Erreur: {e}")
        return jsonify({"status": "ok"}), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)