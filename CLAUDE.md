# Aktiescreener (rightspice/claude-v3)

Svara användaren på svenska, enkelt och med korta, numrerade steg. Användaren är inte utvecklare.

## Mål
En automatisk screener: de 3 starkaste temana (plus plats 4–5), de starkaste aktierna i varje tema och om de har CANSLIM-stöd.
Användaren ska inte behöva skanna själv och gör den tekniska analysen själv.

## Regler
- Bara riktig data. "Hittar ej" när data saknas. Inga handgjorda aktielistor i urvalet.
- Stark aktie: 1M >= 30 %, 3M >= 60 % eller 6M >= 100 % (med omsättning, ADR och börsvärde, se canslim.py).
- CANSLIM-stöd: 3 senaste kvartalen godkända (EPS och försäljning >= 25 %) och RS >= 80. Stödet sållar inte bort aktier på förstasidan.
- N mäts inte än. Inget filter på avstånd från högsta, inget YTD.
- Repot är publikt: inga lösenord, nycklar eller e-postadresser i koden (SEC_USER_AGENT ligger som hemlighet).

## Filer
rank_v3.py (marknad) -> canslim.py (screener) -> styrka.py (förstasida). Körs av .github/workflows/v3.yml.
Resultat i docs/ (data.json). Publiceras på https://rightspice.github.io/claude-v3/
