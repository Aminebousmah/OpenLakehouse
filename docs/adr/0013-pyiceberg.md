# ADR 0013 : publier les prévisions avec PyIceberg

## Contexte
Les prévisions tiennent dans quelques dizaines de milliers de lignes. Elles doivent être lisibles par Trino, Spark et Superset, comme les autres tables.

## Options
- **Spark** : déjà présent, mais il faudrait démarrer une JVM et y copier le modèle pour quelques mégaoctets.
- **`INSERT` par Trino** : lent ligne à ligne, et l'écriture en lot demande un fichier intermédiaire.
- **PyIceberg** : écrit directement depuis Python, par le même catalogue.

## Décision
PyIceberg. La table `ml.zone_demand_forecast` est partitionnée par jour. Republier des jours remplace exactement ces jours, en une transaction.

## Conséquences
- Trois moteurs partagent la même table : c'est l'intérêt d'un format ouvert.
- La CI démarre MinIO, le catalogue et Trino, écrit avec PyIceberg, relit avec le rôle analyste et vérifie que ce rôle ne peut pas écrire.
- Un schéma de plus à gouverner : les règles Trino ouvrent `ml` en lecture seule aux analystes.
