"""Gestione interventi: una versione minimale di Gestendo per l'amministratore di condominio (AC).

Servizio a sé (container "interventi"), con due interfacce su due porte:
  - amministrazione (admin.py): registra gli AC e ne assegna le credenziali;
  - AC (ac.py): condomini, segnalazioni con il loro workflow, rubrica degli operai,
    manutenzioni periodiche e fatture.
I dati stanno nello stesso PostgreSQL del sistema, nello schema "interventi" (db.py).
"""
