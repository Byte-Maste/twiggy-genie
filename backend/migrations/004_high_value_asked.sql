-- Totals above ₹2,000: when place_order first answered "ask the user again" for this preview.
-- acknowledge_high_value only counts after that, so a client can't skip the second confirmation.

ALTER TABLE order_previews ADD COLUMN high_value_asked_at timestamptz;
