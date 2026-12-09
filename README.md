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


## Audit triennale e rotazione dinamica

Il workflow estende lo storico prezzi dal **1 gennaio 2020**, così da disporre di quasi due anni di riscaldamento e testare il triennio dal **7 dicembre 2023** fino all'ultima chiusura disponibile. Esegue anche `scripts/calculate_dynamic_rotation.py` e pubblica `data/dynamic_rotation.json`.

Il motore confronta tre varianti:
1. **Rotazione mensile a pesi uguali:** massimo cinque strumenti, 20% ciascuno; liquidità residua se i candidati sono meno di cinque.
2. **Rotazione mensile modulata:** pesi 30%, 25%, 20%, 15%, 10% in ordine di forza relativa; la liquidità resta non investita se mancano candidati.
3. **Rotazione modulata con filtro severo:** stessa modulazione, ma richiede anche ROC63 positivo, volatilità a 20 sedute non superiore al 40% e drawdown dal massimo a 63 sedute non peggiore di -18%.

L'universo dinamico include esclusivamente strumenti marcati `unleveraged` in `data/instruments.json`, con almeno 1.100 osservazioni e storico utile al periodo di riscaldamento. Il ranking combina ROC63 (40%), ROC126 (35%) e ROC252 (25%); il filtro comune richiede prezzo sopra MA200 e ROC38 positivo. Il segnale è calcolato a fine mese e applicato dalla seduta successiva, per evitare look-ahead.

I tre motori dinamici sono simulati con capitale di riferimento di 100.000 EUR, quote intere (arrotondamento per difetto), pesi obiettivo in percentuali intere e liquidità residua. Il segnale mensile è applicato solo dalla seduta successiva; le quantità restano ferme fino al successivo ribilanciamento, quindi i pesi effettivi derivano con il mercato. I prezzi adjusted close sono usati come proxy esecutiva e di valorizzazione: il test è più realistico di un ribilanciamento giornaliero, ma non replica prezzi limite, spread o esecuzioni intraday. I portafogli statici sono benchmark buy-and-hold: quote intere acquistate una volta e mantenute, senza riequilibrio quotidiano. L'audit riporta rendimento totale, CAGR, volatilità annualizzata, massimo drawdown, Sharpe a tasso zero, turnover e sensibilità netta ipotetica con costo di 10 bps sul turnover one-way. Il report mensile mostra composizione, quantità intere, contributi dei singoli ETF e costi stimati. Nessuna interpolazione dei prezzi; i giorni di chiusura del singolo mercato non generano rendimento per quello strumento. Commissioni reali, spread e imposte sono esclusi. Se un benchmark non dispone dello storico necessario, viene marcato incompleto anziché ricostruito.

**Nota:** l'estensione a tre anni è subordinata al completamento del primo download storico da Yahoo Finance. Finché il nuovo workflow non termina, la dashboard può mostrare l'audit come non ancora disponibile. I risultati sono simulazioni e non performance di un conto reale.


**Limiti dell'audit storico:** l'universo dinamico deriva dall'anagrafica attuale e non ricostruisce le disponibilità storiche degli strumenti (possibile survivorship bias). I portafogli statici sono pesi obiettivo attuali riapplicati al passato, non registrazioni di portafogli realmente detenuti nel 2021. La comparazione va quindi letta come test metodologico esplorativo, non come prova di rendimento ottenibile ex ante.
