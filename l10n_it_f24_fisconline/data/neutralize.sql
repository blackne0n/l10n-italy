-- a neutralized copy never logs in to Fisconline with the saved login
UPDATE res_company
   SET l10n_it_f24_fisconline_secret = NULL,
       l10n_it_f24_fisconline_saved = NULL;
