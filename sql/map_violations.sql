-- MAP violations: advertised price below the policy price on that day, per seller and delivery area.
-- During an approved promotion window the floor is the promo floor, not the MAP price.
SELECT po.tenant_id, l.listing_id, l.seller_id, l.marketplace_id, l.product_id,
       CAST(po.observed_at AS date) AS obs_date, po.zip, po.price,
       CASE WHEN CAST(po.observed_at AS date) BETWEEN CAST(mp.promo_start AS date) AND CAST(mp.promo_end AS date)
            THEN mp.promo_floor ELSE mp.map_price END AS floor_price,
       mp.map_price
FROM price_observation po
JOIN listing l    ON l.listing_id = po.listing_id AND l.tenant_id = po.tenant_id
JOIN map_policy mp ON mp.product_id = l.product_id AND mp.tenant_id = l.tenant_id
WHERE CAST(po.observed_at AS date) BETWEEN CAST(mp.effective_from AS date) AND CAST(mp.effective_to AS date)
  AND po.price < CASE WHEN CAST(po.observed_at AS date) BETWEEN CAST(mp.promo_start AS date) AND CAST(mp.promo_end AS date)
                      THEN mp.promo_floor ELSE mp.map_price END
