-- Sellers with an active matched listing for a brand who are not on that brand's authorised list.
-- Rule-based counterfeit signals are a baseline for the agent's triage experiment later.
WITH active AS (
  SELECT l.tenant_id, p.brand_id, l.seller_id, l.marketplace_id,
         COUNT(*) AS listings, MIN(l.match_confidence) AS min_match,
         SUM(CASE WHEN l.title <> p.title THEN 1 ELSE 0 END) AS title_mismatches
  FROM listing l JOIN product p ON p.product_id = l.product_id AND p.tenant_id = l.tenant_id
  WHERE CAST(l.last_seen AS date) >= DATE '2026-12-24'
  GROUP BY l.tenant_id, p.brand_id, l.seller_id, l.marketplace_id
),
prices AS (
  SELECT l.tenant_id, p.brand_id, l.seller_id, AVG(po.price / p.msrp) AS price_to_msrp
  FROM price_observation po
  JOIN listing l ON l.listing_id = po.listing_id AND l.tenant_id = po.tenant_id
  JOIN product p ON p.product_id = l.product_id AND p.tenant_id = l.tenant_id
  GROUP BY l.tenant_id, p.brand_id, l.seller_id
)
SELECT a.tenant_id, a.brand_id, a.seller_id, s.name AS seller_name, a.marketplace_id,
       COALESCE(sa.status, 'unknown') AS auth_status, a.listings,
       ROUND(pr.price_to_msrp, 2) AS price_to_msrp, s.rating, s.first_seen,
       (CASE WHEN pr.price_to_msrp < 0.5 THEN 1 ELSE 0 END
      + CASE WHEN CAST(s.first_seen AS date) >= DATE '2026-11-30' THEN 1 ELSE 0 END
      + CASE WHEN s.rating < 3.5 THEN 1 ELSE 0 END
      + CASE WHEN a.title_mismatches > 0 THEN 1 ELSE 0 END
      + CASE WHEN a.min_match < 0.85 THEN 1 ELSE 0 END) AS counterfeit_signals
FROM active a
JOIN seller s ON s.seller_id = a.seller_id
LEFT JOIN seller_authorisation sa
  ON sa.tenant_id = a.tenant_id AND sa.brand_id = a.brand_id AND sa.seller_id = a.seller_id
LEFT JOIN prices pr ON pr.tenant_id = a.tenant_id AND pr.brand_id = a.brand_id AND pr.seller_id = a.seller_id
WHERE COALESCE(sa.status, 'unknown') <> 'authorised'
ORDER BY counterfeit_signals DESC, a.listings DESC
