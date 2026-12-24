# ADR 0012 : prévoir la demande par zone, avec deux horizons

## Contexte
La couche gold décrit le passé. La question utile à un exploitant est la suivante : combien de courses partiront de chaque zone, à quelle heure ? Un modèle n'a d'intérêt que s'il bat une règle simple, sur un mois qu'il n'a pas vu.

## Options
- **La moyenne des 4 dernières semaines**, même jour et même heure : aucune maintenance, et déjà difficile à battre.
- **Un modèle par zone** : simple à lire, mais il n'apprend rien d'une zone à l'autre.
- **Un seul LightGBM pour toutes les zones** : il partage ce qu'il apprend.

## Décision
Un seul LightGBM, avec une perte de Poisson, et deux horizons aux variables distinctes :

- **la veille** : la journée est prévue à minuit, donc aucune mesure de moins de 24 heures ;
- **une heure avant** : le modèle voit aussi les trois dernières heures, et leur écart à l'habitude.

Le modèle est ensuite mélangé à la meilleure règle simple. Le poids est choisi sur la validation, jamais sur le test.

Les variables et le poids ont été choisis sur la fin mars. Une première version, apprise sur trois mois, faisait moins bien que la moyenne sur avril. L'historique a donc été étendu à septembre 2023, et l'horizon d'une heure ajouté. Avril a été vu lors de ce premier essai : il a révélé le problème, mais n'a servi à régler aucun paramètre.

## Conséquences
- À la veille, le gain est réel mais mince : 16,3 % d'erreur contre 17,1 %. La moyenne resterait un choix défendable.
- À une heure, il est net : 13,7 % contre 16,1 % pour la règle corrigée des dernières heures.
- Des tests modifient les heures à venir et vérifient qu'aucune variable ne change.
