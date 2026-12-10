-- FlatPulse — registre des sources (#147). Chargé après sql/schema.sql.
--
-- Les débits sont ceux mesurés dans docs/spike-agencies.md : un ban = une source
-- perdue, ne pas les relever sans nouvelle mesure. rate_limit_rpm est le nombre de
-- requêtes par minute autorisées, poll_interval_s l'intervalle entre deux polls.
--
-- Rejouable : rejoué à chaque déploiement, il met à jour les sources existantes
-- sans créer de doublon. Il ne touche pas is_active : une source coupée en base
-- reste coupée après un déploiement.
--
-- Garder RATE_LIMITS_RPM de tests/integration/test_live_sources.py aligné.

INSERT INTO sources (slug, name, base_url, scraper_class, poll_interval_s, rate_limit_rpm)
VALUES
    ('naef',     'Naef Immobilier',     'https://www.naef.ch/wp-admin/admin-ajax.php?action=get_all_props&type=Location', 'NaefScraper',     120, 10),
    ('burger',   'Rodolphe Burger SA',  'https://www.burger-sa.ch/sitemap.php',                                            'BurgerScraper',   120,  4),
    ('comptoir', 'Comptoir Immobilier', 'https://comptoir-immo.ch/location/',                                              'ComptoirScraper', 120,  6)
ON CONFLICT (slug) DO UPDATE SET
    name            = EXCLUDED.name,
    base_url        = EXCLUDED.base_url,
    scraper_class   = EXCLUDED.scraper_class,
    poll_interval_s = EXCLUDED.poll_interval_s,
    rate_limit_rpm  = EXCLUDED.rate_limit_rpm;
