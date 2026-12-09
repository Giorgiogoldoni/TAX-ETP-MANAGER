# TAX & ETP MANAGER

Sistema autonomo di **gestione dinamica di mercato** per ETF, ETN, ETC e certificati, con modulo fiscale italiano separato.

## Priorità strategica

La priorità è la qualità delle decisioni di investimento: selezione, mantenimento, riduzione e sostituzione degli strumenti in base a trend, momentum, forza relativa e rischio. La fiscalità è un livello successivo di ottimizzazione del risultato netto; non deve alterare un segnale di mercato valido.

## Architettura

- `index.html`: dashboard operativa.
- `data/portfolio.json`: posizioni e prezzi di carico.
- `data/instruments.json`: anagrafica strumenti, ISIN e caratteristiche.
- `data/market_snapshot.json`: osservazioni di mercato importate o aggiornate.
- `data/strategy.json`: parametri e pesi del modello.
- `modules/market-engine.js`: calcolo trasparente dei segnali.
- `data/tax_ledger.json`: registro fiscale separato.

## Modello di mercato iniziale

Il modello è predisposto per integrare gli strumenti già utilizzati nel progetto dell'investitore:

- ROC 38 e medie mobili 38/200: momentum e filtro di regime.
- AO ed EMA: conferma della direzione.
- Forza relativa e breadth: selezione e ampiezza del mercato.
- Volatilità e drawdown: controllo del rischio.

Il motore non inventa dati: se un indicatore o un prezzo manca, il relativo contributo è marcato come non disponibile e il segnale resta incompleto. Pesi e soglie sono configurabili in `data/strategy.json`.

## Regole decisionali

1. Il segnale di mercato è calcolato senza usare la posizione fiscale.
2. Il punteggio è una sintesi informativa, non una previsione né un ordine automatico.
3. Un dato mancante non viene trattato come neutrale o positivo.
4. Nessuna operazione viene suggerita solo per generare una minusvalenza.
5. Prima di una vendita si valuta separatamente l'effetto fiscale, i costi, lo spread e la coerenza del reinvestimento.
6. Le classificazioni fiscali si verificano per ISIN, prospetto/KID, documentazione dell'emittente e fonti ufficiali.

## Aggiornamento dati

La dashboard legge file JSON versionati nel repository. In questa prima fase non esiste ancora un feed prezzi automatico: i dati devono essere importati o aggiornati da una fonte affidabile, indicando data, valuta e fonte. Non presentare mai la dashboard come quotazione in tempo reale.

## Prossimi sviluppi

1. Importazione del portafoglio reale e delle watchlist.
2. Collegamento ai dati storici e calcolo degli indicatori.
3. Backtest e calibrazione del modello senza overfitting.
4. Ranking dinamico e proposte di rotazione.
5. Simulatore fiscale delle operazioni candidate.


## Rendimenti dei portafogli modello e tracciamento pesi

Il workflow `update-history.yml`, dopo l'aggiornamento dello storico prezzi, esegue anche `scripts/calculate_portfolio_performance.py` e aggiorna:

- `data/portfolio_performance.json`: rendimenti cumulati, CAGR, volatilità annualizzata, massimo drawdown, Sharpe con tasso privo di rischio pari a zero e serie Base 100 per ciascun portafoglio.
- `data/target_changes.json`: baseline delle allocazioni e registro delle successive variazioni di composizione e peso.
- La dashboard mostra un grafico comparativo dei quattro portafogli, normalizzato a Base 100 sulle sole date comuni a tutti gli strumenti.

Il file `data/portfolio_performance.json` include anche `monthly_comparison`: rendimenti mensili dei quattro portafogli calcolati sulle stesse date comuni, da chiusura mensile a chiusura mensile. Il primo mese è parziale perché la serie inizia dalla prima seduta disponibile; anche l'ultimo mese è indicato come parziale se lo storico non arriva all'ultima seduta del mese. La dashboard presenta grafico a barre e tabella mensile.

**Metodo:** investimento iniziale sui pesi obiettivo, buy-and-hold senza ribilanciamenti; prezzo rettificato quando disponibile, altrimenti chiusura; liquidità a rendimento zero. Non vengono interpolati prezzi mancanti. I costi, le imposte e le commissioni sono esclusi. Le simulazioni non rappresentano il rendimento del conto reale. Il registro delle variazioni parte dalla prima baseline generata dal nuovo motore: non ricostruisce retroattivamente le modifiche precedenti.

## Avvertenza

Strumento di supporto informativo, non consulenza finanziaria o fiscale personalizzata. Le regole fiscali vanno verificate con l'intermediario o un professionista. Non inserire credenziali, dati bancari o documenti personali nel repository pubblico.
