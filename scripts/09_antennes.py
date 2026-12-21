"""Repère les antennes du réseau de distribution : carte/data/antennes.json.

Méthode (cadrage « décision à court terme » du SGPE et de la DGEC, novembre 2026, d'après AMORCE) : pour un
point du réseau, on regarde tout ce qui se trouve en aval. Une antenne est une partie du réseau reliée au reste
par une seule conduite : la couper n'isole personne d'autre. Sont retenues les antennes
- de LONGUEUR_MIN à LONGUEUR_MAX mètres, la plus grande possible à chaque fois (elles ne se recouvrent pas) ;
- sans usage à conserver en aval (site de biométhane, industrie non substituable, station GNV) ;
- situées dans une seule commune (sinon la conduite sert au transit vers une autre commune).

Limites, à lever avec le gestionnaire :
- le sens d'alimentation n'est pas publié : l'amont est supposé être la plus grande partie bouclée de chaque
  réseau. Les points de livraison du transport ne sont pas publiés non plus ; une antenne proche du tracé NaTran
  (précis à 250 m) est signalée, car elle peut être l'arrivée du gaz ;
- deux tronçons dont les extrémités sont à moins de RACCORD mètres sont considérés comme reliés ;
- ni le matériau, ni l'âge, ni les clients ne sont publiés. Les adresses proches du réseau (BAN) donnent un
  maximum de bâtiments desservis, pas un nombre de clients.

antennes.json : q, l'unité des coordonnées, reseaux (bilan par gestionnaire), gnv (stations du territoire),
flou (commune -> [MWh, adresses] du gaz publié à l'adresse mais non placé sur une conduite) et antennes :
  id, c commune, g gestionnaire, m longueur, a adresses à moins de ADRESSE_MAX mètres, f extrémités,
  p part (%) du réseau de ce gestionnaire dans la commune, v points à vérifier (codes ci-dessous),
  k [MWh, adresses] du gaz publié à l'adresse (SDES : professionnels, immeubles d'au moins 10 logements ou plus
  de 200 MWh ; les maisons n'y sont pas),
  s écoles et EHPAD proches [type, nom], l lignes encodées comme les autres couches.
  Codes : transport, biomethane, industrie, chaleur, continuite, utilisee (le gaz publié à l'adresse suffit à
  dépasser DENSITE_FAIBLE), adresses (moins de ADRESSES_MIN adresses).
Python seul : ni GDAL ni QGIS. Sources : python3 scripts/00_telecharger.py reseau_ore adresses67 adresses68 gaz_adresse gnv ecoles ehpad
"""
import csv
import gzip
import importlib
import json
import math
import os
from collections import Counter, defaultdict

from commun import CARTE_DATA, SOURCES

cre = importlib.import_module("08_criteres_cre")
lambert93, Communes = cre.lambert93, cre.Communes

SRC_GNV = os.path.join(SOURCES, "stations-gnv-alsace.csv")
SRC_ECOLES = os.path.join(SOURCES, "ecoles-alsace.csv")
SRC_EHPAD = os.path.join(SOURCES, "ehpad-alsace.csv")
SRC_GAZ_ADRESSE = os.path.join(SOURCES, "gaz-adresse-alsace.csv")
SRC_ADRESSES = [os.path.join(SOURCES, f"adresses-{d}.csv.gz") for d in ("67", "68")]

LONGUEUR_MIN = 500      # m : seuil d'AMORCE
LONGUEUR_MAX = 5000     # m : au-delà, ce n'est plus une antenne mais un quartier ou un village (planification de long terme)
RACCORD = 0.5           # m : tolérance de raccordement entre tronçons
AUTRE_COMMUNE = 100     # m de réseau tolérés dans une commune voisine (tracés en limite)
ADRESSE_MAX = 40        # m entre une adresse et la conduite
SENSIBLE_MAX = 60       # m entre une école ou un EHPAD et la conduite
BIOMETHANE_MAX = 500    # m : le poste d'injection peut être à l'écart du site
INDUSTRIE_MAX = 150     # m
GNV_MAX = 100           # m
CHALEUR_MAX = 50        # m entre le tracé d'un réseau de chaleur qui utilise du gaz et l'antenne
TRANSPORT_MAX = 300     # m : précision du tracé NaTran (250 m)
ADRESSES_MIN = 3        # en dessous, la conduite alimente plutôt un poste ou un gros client
DENSITE_FAIBLE = 0.5    # MWh par mètre : même repère que dans app.js
CONTINUITE_MAX = 120    # m entre une extrémité et un territoire dont le réseau n'est pas publié
Q_ANTENNE = 5           # m : plus fin que les autres couches, pour suivre les rues
MAILLE = 100            # m : grille de recherche


def decoder(l, q):
    x = y = 0
    pts = []
    for i in range(0, len(l), 2):
        x += l[i]
        y += l[i + 1]
        pts.append((x * q, y * q))
    return pts


def encoder(pts):
    out, px, py = [], 0, 0
    for a, b in pts:
        x, y = round(a / Q_ANTENNE), round(b / Q_ANTENNE)
        if out and x == px and y == py:
            continue
        out += [x - px, y - py]
        px, py = x, y
    return out


class Segments:
    """Segments rangés dans une grille, pour trouver le plus proche d'un point."""

    def __init__(self):
        self.grille = defaultdict(list)

    def ajouter(self, pts, objet):
        s = 0.0
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            d = math.hypot(bx - ax, by - ay)
            seg = (ax, ay, bx, by, s, d, objet)
            for i in range(int(min(ax, bx) // MAILLE), int(max(ax, bx) // MAILLE) + 1):
                for j in range(int(min(ay, by) // MAILLE), int(max(ay, by) // MAILLE) + 1):
                    self.grille[i, j].append(seg)
            s += d

    def autour(self, x, y, rayon):
        """(distance, abscisse sur la ligne, objet) des segments à moins de rayon mètres."""
        for i in range(int((x - rayon) // MAILLE), int((x + rayon) // MAILLE) + 1):
            for j in range(int((y - rayon) // MAILLE), int((y + rayon) // MAILLE) + 1):
                for ax, ay, bx, by, s, d, o in self.grille.get((i, j), ()):
                    t = max(0, min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / (d * d))) if d else 0
                    e = math.hypot(x - ax - t * (bx - ax), y - ay - t * (by - ay))
                    if e <= rayon:
                        yield e, s + t * d, o

    def proche(self, x, y, rayon):
        return min(self.autour(x, y, rayon), key=lambda r: r[0], default=None)


def lire_reseau():
    """Lignes (points Lambert-93, commune) par gestionnaire."""
    out = defaultdict(list)
    with gzip.open(cre.SRC_RESEAU_ORE, "rt", encoding="utf-8") as fh:
        for ligne in fh:
            r = json.loads(ligne)
            geom = json.loads(r["geometry"]) if isinstance(r["geometry"], str) else r["geometry"]
            for coords in cre.lignes_geojson(geom):
                pts = [lambert93(*c[:2]) for c in coords]
                if len(pts) > 1 and cre.longueur(pts) > 0.01:
                    out[cre.NOMS_GRD.get(r["nom_grd"], r["nom_grd"])].append((pts, (r["code_insee"] or "").zfill(5)))
    return out


def couper(pts, coupes):
    """Découpe une ligne aux abscisses données (triées, extrémités comprises)."""
    morceaux, cumul, s = [], [0.0], 0.0
    for a, b in zip(pts, pts[1:]):
        s += math.hypot(b[0] - a[0], b[1] - a[1])
        cumul.append(s)

    def en(d):
        for k in range(1, len(pts)):
            if d <= cumul[k] or k == len(pts) - 1:
                long = cumul[k] - cumul[k - 1]
                t = min(1, (d - cumul[k - 1]) / long) if long else 0
                return tuple(pts[k - 1][i] + t * (pts[k][i] - pts[k - 1][i]) for i in (0, 1))
    for a, b in zip(coupes, coupes[1:]):
        morceaux.append([en(a)] + [pts[k] for k in range(len(pts)) if a < cumul[k] < b] + [en(b)])
    return morceaux


def graphe(lignes):
    """Arêtes (u, v, longueur, points, commune) : lignes reliées par leurs extrémités et coupées aux piquages."""
    # 1. extrémités regroupées à RACCORD près (union-find)
    ext = [p for pts, _ in lignes for p in (pts[0], pts[-1])]
    parent = list(range(len(ext)))

    def racine(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    cases = defaultdict(list)
    for i, (x, y) in enumerate(ext):
        a, b = int(x // RACCORD), int(y // RACCORD)
        for da in (-1, 0, 1):
            for db in (-1, 0, 1):
                for j in cases.get((a + da, b + db), ()):
                    if math.hypot(x - ext[j][0], y - ext[j][1]) <= RACCORD:
                        parent[racine(i)] = racine(j)
        cases[a, b].append(i)
    # 2. piquages : extrémité posée au milieu d'une autre ligne
    segs = Segments()
    for k, (pts, _) in enumerate(lignes):
        segs.ajouter(pts, k)
    longueurs = [cre.longueur(pts) for pts, _ in lignes]
    coupes = [{0.0: racine(2 * k), longueurs[k]: racine(2 * k + 1)} for k in range(len(lignes))]
    for i, (x, y) in enumerate(ext):
        for _, s, k in segs.autour(x, y, RACCORD):
            if k != i // 2 and RACCORD < s < longueurs[k] - RACCORD and racine(i) not in (racine(2 * k), racine(2 * k + 1)):
                if racine(i) not in coupes[k].values():
                    coupes[k][s] = racine(i)
    aretes = []
    for (pts, commune), c in zip(lignes, coupes):
        ab = sorted(c)
        for a, b, m in zip(ab, ab[1:], couper(pts, ab)):
            aretes.append((c[a], c[b], b - a, m, commune))
    return aretes


def blocs(aretes):
    """Parties bouclées du réseau et conduites uniques (ponts) qui les relient. Tarjan, sans récursion."""
    voisins = defaultdict(list)
    for e, (u, v, *_ ) in enumerate(aretes):
        voisins[u].append((v, e))
        if v != u:
            voisins[v].append((u, e))
    ordre, bas, ponts, t = {}, {}, set(), 0
    for depart in voisins:
        if depart in ordre:
            continue
        ordre[depart] = bas[depart] = t = t + 1
        pile = [(depart, None, iter(voisins[depart]))]
        while pile:
            u, par, it = pile[-1]
            for v, e in it:
                if e == par:
                    continue
                if v in ordre:
                    bas[u] = min(bas[u], ordre[v])
                else:
                    ordre[v] = bas[v] = t = t + 1
                    pile.append((v, e, iter(voisins[v])))
                    break
            else:
                pile.pop()
                if pile:
                    p = pile[-1][0]
                    bas[p] = min(bas[p], bas[u])
                    if bas[u] > ordre[p]:
                        ponts.add(par)
    bloc, n = {}, 0
    for depart in voisins:
        if depart in bloc:
            continue
        bloc[depart] = n
        pile = [depart]
        while pile:
            u = pile.pop()
            for v, e in voisins[u]:
                if e not in ponts and v not in bloc:
                    bloc[v] = n
                    pile.append(v)
        n += 1
    return bloc, ponts, voisins


def arbre(aretes, bloc, ponts):
    """Arbre des blocs, enraciné sur la plus grande partie bouclée de chaque réseau connexe."""
    internes, liens = defaultdict(list), defaultdict(list)
    for e, (u, v, *_ ) in enumerate(aretes):
        if e in ponts:
            liens[bloc[u]].append((bloc[v], e))
            liens[bloc[v]].append((bloc[u], e))
        else:
            internes[bloc[u]].append(e)
    poids = {b: sum(aretes[e][2] for e in internes[b]) for b in set(bloc.values())}
    vus, racines, enfants = set(), [], defaultdict(list)
    for depart in sorted(poids):
        if depart in vus:
            continue
        comp, pile = [], [depart]
        vus.add(depart)
        while pile:
            b = pile.pop()
            comp.append(b)
            for v, _ in liens[b]:
                if v not in vus:
                    vus.add(v)
                    pile.append(v)
        r = max(comp, key=lambda b: poids[b])
        if poids[r] < 50:   # réseau sans boucle : on part de son centre de gravité
            r = centre_arbre(comp, liens, aretes)
        racines.append(r)
        pile, par = [r], {r: None}
        while pile:
            b = pile.pop()
            for v, e in liens[b]:
                if v not in par:
                    par[v] = b
                    enfants[b].append((v, e))
                    pile.append(v)
    return racines, enfants, internes


def centre_arbre(comp, liens, aretes):
    """Bloc qui partage le mieux la longueur : aucune branche ne dépasse la moitié du total."""
    ordre, par, pile = [], {comp[0]: None}, [comp[0]]
    while pile:
        b = pile.pop()
        ordre.append(b)
        for v, e in liens[b]:
            if v not in par:
                par[v] = (b, e)
                pile.append(v)
    s = defaultdict(float)
    pire = defaultdict(float)
    for b in reversed(ordre):
        if par[b]:
            p, e = par[b]
            w = s[b] + aretes[e][2]
            s[p] += w
            pire[p] = max(pire[p], w)
    total = s[comp[0]]
    return min(comp, key=lambda b: max(pire[b], total - s[b]))


def lire_points(chemin):
    if not os.path.exists(chemin):
        print(f"  absent : {os.path.basename(chemin)} (python3 scripts/00_telecharger.py)")
        return []
    with open(chemin, encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh, delimiter=";"))


def points_geo(chemin):
    """Points d'un CSV, en Lambert-93 (colonnes x, y) ou en degrés (latitude, longitude)."""
    out = []
    for r in lire_points(chemin):
        if r.get("x") and r.get("y"):
            out.append({**r, "xy": (float(r["x"]), float(r["y"]))})
        elif r.get("longitude") and r.get("latitude"):
            out.append({**r, "xy": lambert93(float(r["longitude"]), float(r["latitude"]))})
    return out


def lire_json(nom):
    with open(os.path.join(CARTE_DATA, nom), encoding="utf-8") as fh:
        return json.load(fh)


def chainer(morceaux):
    """Recolle les morceaux bout à bout, pour un tracé plus léger."""
    cle = lambda p: (round(p[0], 1), round(p[1], 1))
    libres = [list(m) for m in morceaux]
    bouts = defaultdict(list)
    for i, m in enumerate(libres):
        bouts[cle(m[0])].append(i)
        bouts[cle(m[-1])].append(i)
    pris, out = set(), []
    for i in range(len(libres)):
        if i in pris:
            continue
        pris.add(i)
        ligne = libres[i]
        for _ in range(2):
            while True:
                suite = [j for j in bouts[cle(ligne[-1])] if j not in pris]
                if len(bouts[cle(ligne[-1])]) != 2 or not suite:
                    break
                pris.add(suite[0])
                m = libres[suite[0]]
                ligne = ligne + (m if cle(m[0]) == cle(ligne[-1]) else m[::-1])[1:]
            ligne = ligne[::-1]
        out.append(ligne)
    return out


if __name__ == "__main__":
    manquants = [f for f in [cre.SRC_RESEAU_ORE, *SRC_ADRESSES] if not os.path.exists(f)]
    if manquants:   # sources lourdes non versionnées : on garde le fichier déjà produit
        print("absent :", ", ".join(os.path.basename(f) for f in manquants), "-> antennes.json conservé tel quel")
        raise SystemExit
    communes, transition, criteres = Communes(), lire_json("transition.json"), lire_json("cre.json")
    meta = lire_json("conso.json")
    com = criteres["communes"]
    reseaux = lire_reseau()
    # communes au gaz dont aucun tracé n'est publié : une conduite peut s'y prolonger sans qu'on le voie
    non_publiees = {c for c, d in meta["conso"].items() if (d.get("n") or [0])[-1] and not com.get(c, {}).get("km")}

    # tout le réseau dans une grille : chaque adresse ou usage va à la conduite la plus proche
    aretes_de, grille = {}, Segments()
    for grd, lignes in reseaux.items():
        aretes_de[grd] = graphe(lignes)
        for e, (_, _, _, pts, _) in enumerate(aretes_de[grd]):
            grille.ajouter(pts, (grd, e))

    conserver = defaultdict(list)   # (gestionnaire, arête) -> usages à conserver
    places = defaultdict(set)       # usage situé sur le réseau, par commune
    def situer(usage, commune, xy, rayon):
        p = grille.proche(*xy, rayon)
        if p:
            conserver[p[2]].append(usage)
            places[usage].add(commune)
        return p
    sites = [(s["c"], (s["x"], s["y"])) for s in transition["biomethane"]]
    for c, xy in sites:
        situer("biomethane", c, xy, BIOMETHANE_MAX)
    # une industrie ne compte que si sa commune consomme du gaz en NAF 20, 23 ou 24 sur la distribution
    for s in criteres["industries"]:
        if com.get(s["c"], {}).get("naf"):
            situer("industrie", s["c"], (s["x"], s["y"]), INDUSTRIE_MAX)
    gnv = [s for s in points_geo(SRC_GNV) if s["statut"] != "fermée"]   # ouvertes et en projet
    for s in gnv:
        s["place"] = bool(situer("gnv", s["code_insee"], s["xy"], GNV_MAX))
    # usages connus à la commune seulement : ils n'excluent pas, ils sont signalés
    a_situer = {"biomethane": {s["c"] for s in criteres["injection"]} | {c for c, _ in sites if c not in places["biomethane"]},
                "industrie": {c for c, d in com.items() if d.get("naf") and (d["naf"][0] >= 1000 or d["naf"][2]) and c not in places["industrie"]}}

    adresses = Counter()
    for chemin in SRC_ADRESSES:
        with gzip.open(chemin, "rt", encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter=";"):
                if r["x"] and r["y"]:
                    p = grille.proche(float(r["x"]), float(r["y"]), ADRESSE_MAX)
                    if p:
                        adresses[p[2]] += 1
    gaz, total_gaz, situe = defaultdict(lambda: [0.0, 0]), 0.0, 0.0
    flou = defaultdict(lambda: [0.0, 0])   # commune -> gaz publié qu'on n'a pas pu placer sur une conduite
    for r in lire_points(SRC_GAZ_ADRESSE):
        mwh, p = float(r["mwh"] or 0), None
        total_gaz += mwh
        if r["niveau"] == "housenumber" and float(r["qualite"] or 0) >= 0.5:   # une rue entière ne situe pas une conduite
            p = grille.proche(*lambert93(float(r["longitude"]), float(r["latitude"])), SENSIBLE_MAX)
            if p:
                gaz[p[2]][0] += mwh
                gaz[p[2]][1] += 1
                situe += mwh
        if not p:
            flou[r["code_insee"]][0] += mwh
            flou[r["code_insee"]][1] += 1
    print(f"gaz publié à l'adresse : {total_gaz / 1000:.0f} GWh, dont {situe / 1000:.0f} situés sur une conduite")
    sensibles = defaultdict(list)
    for genre, chemin in (("école", SRC_ECOLES), ("EHPAD", SRC_EHPAD)):
        for r in points_geo(chemin):
            p = grille.proche(*r["xy"], SENSIBLE_MAX)
            if p:
                sensibles[p[2]].append([genre, r["nom"]])

    transport, chaleur = Segments(), Segments()
    nat = lire_json("natran.json")
    for l in nat["l"]:
        transport.ajouter(decoder(l, nat["q"]), None)
    ch = transition["chaleur"]
    for r in ch["reseaux"]:
        if (r["gaz"] or 0) > 0:
            for l in r.get("l", []):
                chaleur.ajouter(decoder(l, ch["q"]), r["nom"])
            if r.get("pt"):
                x, y = r["pt"]
                chaleur.ajouter([(x, y), (x + 1, y)], r["nom"])

    sortie, bilan = [], {}
    for grd, aretes in aretes_de.items():
        bloc, ponts, voisins = blocs(aretes)
        racines, enfants, internes = arbre(aretes, bloc, ponts)
        km_commune = Counter()
        for _, _, m, _, c in aretes:
            km_commune[c] += m
        # cumul de l'aval, des feuilles vers la racine
        ordre, pile = [], list(racines)
        while pile:
            b = pile.pop()
            ordre.append(b)
            pile += [v for v, _ in enfants[b]]
        aval = {}
        for b in reversed(ordre):
            par_commune, garde = Counter(), 0
            for e in internes[b]:
                par_commune[aretes[e][4]] += aretes[e][2]
                garde += len(conserver.get((grd, e), ()))
            for v, e in enfants[b]:
                par_commune.update(aval[v][0])
                par_commune[aretes[e][4]] += aretes[e][2]
                garde += aval[v][1] + len(conserver.get((grd, e), ()))
            aval[b] = (par_commune, garde)
        motifs, retenues = Counter(), []
        pile = [(v, e) for r in racines for v, e in enfants[r]]
        while pile:
            b, e = pile.pop()
            par_commune, garde = aval[b][0].copy(), aval[b][1] + len(conserver.get((grd, e), ()))
            par_commune[aretes[e][4]] += aretes[e][2]
            m = sum(par_commune.values())
            if m < LONGUEUR_MIN:
                continue
            principale = par_commune.most_common(1)[0][0]
            if garde or m > LONGUEUR_MAX or m - par_commune[principale] > AUTRE_COMMUNE:
                motifs["usage à conserver" if garde else "trop longue" if m > LONGUEUR_MAX else "transit entre communes"] += 1
                pile += enfants[b]
                continue
            # toutes les arêtes de l'aval
            ar, p2 = [e], [b]
            while p2:
                x = p2.pop()
                ar += internes[x]
                for v, f in enfants[x]:
                    ar.append(f)
                    p2.append(v)
            retenues.append((principale, m, ar))
        for c, m, ar in retenues:
            noeuds = Counter(n for e in ar for n in aretes[e][:2])
            bouts = [n for n in noeuds if len(voisins[n]) == 1]
            pos = {}
            for e in ar:
                u, v, _, pts, _ = aretes[e]
                pos[u], pos[v] = pts[0], pts[-1]
            v = []
            points = [p for e in ar for p in aretes[e][3]]
            if any(transport.proche(x, y, TRANSPORT_MAX) for x, y in points[::4] + points[-1:]):
                v.append("transport")
            v += [u for u in ("biomethane", "industrie") if c in a_situer[u]]
            if any(chaleur.proche(x, y, CHALEUR_MAX) for x, y in points[::2]):
                v.append("chaleur")

            def hors_champ(n):
                x, y = pos[n]
                for k in range(8):
                    o = communes.code(x + CONTINUITE_MAX * math.cos(k * math.pi / 4), y + CONTINUITE_MAX * math.sin(k * math.pi / 4))
                    if o is None or (o != c and o in non_publiees):
                        return True
                return False
            if any(hors_champ(n) for n in bouts):
                v.append("continuite")
            a = sum(adresses.get((grd, e), 0) for e in ar)
            k = [sum(gaz[grd, e][i] for e in ar if (grd, e) in gaz) for i in (0, 1)]
            if k[0] / m >= DENSITE_FAIBLE:
                v.append("utilisee")
            if a < ADRESSES_MIN:
                v.append("adresses")
            s = []
            for e in ar:
                s += sensibles.get((grd, e), [])
            lignes = [encoder(cre.simplifier(l, 3)) for l in chainer([aretes[e][3] for e in ar])]
            sortie.append({"c": c, "g": grd, "m": round(m), "a": a, "k": [round(k[0]), k[1]], "f": len(bouts),
                           "p": min(100, round(100 * m / km_commune[c])), "v": v, "s": s, "l": [l for l in lignes if len(l) >= 4]})
        total = sum(a[2] for a in aretes)
        bilan[grd] = {"km": round(total / 1000), "ponts": round(100 * sum(aretes[e][2] for e in ponts) / total),
                      "antennes": len(retenues), "km_antennes": round(sum(r[1] for r in retenues) / 1000)}
        print(f"{grd} : {bilan[grd]} | réseaux séparés : {len(racines)} | écartées puis redécoupées : {dict(motifs)}")
    sortie.sort(key=lambda a: (a["c"], -a["m"]))
    rang = Counter()
    for a in sortie:
        rang[a["c"]] += 1
        a["id"] = f"{a['c']}-{rang[a['c']]:02d}"
    cre.ecrire("antennes.json", {"q": Q_ANTENNE, "min": LONGUEUR_MIN, "max": LONGUEUR_MAX, "reseaux": bilan,
                                 "flou": {c: [round(v[0]), v[1]] for c, v in flou.items()},
                                 "gnv": [{"c": s["code_insee"], "nom": s["exploitant"], "rue": s["rue"], "statut": s["statut"], "place": s["place"],
                                          "x": round(s["xy"][0]), "y": round(s["xy"][1])} for s in gnv],
                                 "antennes": sortie})
    print(f"{len(sortie)} antennes | à vérifier : {Counter(v for a in sortie for v in a['v'])} | sans réserve : {sum(not a['v'] for a in sortie)}"
          f" | adresses rattachées : {sum(adresses.values())} | usages situés : { {u: len(c) for u, c in places.items()} }")
