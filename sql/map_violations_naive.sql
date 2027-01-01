-- Baseline that ignores promotion windows. Used to show why the exception logic matters.
SELECT po.tenant_id, l.listing_id, CAST(po.observed_at AS date) AS obs_date, po.zip
FROM price_observation po
JOIN listing l    ON l.listing_id = po.listing_id AND l.tenant_id = po.tenant_id
JOIN map_policy mp ON mp.product_id = l.product_id AND mp.tenant_id = l.tenant_id
WHERE po.price < mp.map_price
