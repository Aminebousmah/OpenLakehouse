# ADR 0014 : un assistant qui écrit du SQL, sans lui faire confiance

## Contexte
Poser une question en français plutôt qu'en SQL ouvre l'entrepôt à plus de monde. Mais une requête générée peut être fausse, coûteuse ou destructrice.

## Options
- **Exécuter la requête telle quelle** : une instruction glissée dans la question suffirait à modifier une table.
- **Filtrer par mots interdits** : facile à contourner, et bloque des requêtes légitimes.
- **Analyser la requête**, puis l'exécuter avec un rôle qui ne peut que lire.

## Décision
La troisième option. `sqlglot` lit la requête et n'accepte qu'une seule lecture des tables gold connues, limitée à 1 000 lignes. Elle part ensuite avec le rôle Trino `analyst`, en lecture seule, et 60 secondes au plus. En cas d'erreur, le modèle a droit à une correction.

Le modèle peut aussi répondre que les données ne permettent pas de conclure. La requête est toujours affichée avec le résultat.

## Conséquences
- Deux barrières indépendantes : si l'analyse laisse passer une écriture, Trino la refuse.
- Une requête permise peut rester fausse. Seule la relecture du SQL affiché protège de cela.
- La qualité des réponses n'est pas mesurée : il faudrait une clé d'API et un jeu de questions de référence. Seuls le garde-fou et l'enchaînement des étapes sont testés.
