-- Support chats where the guest was still unhappy at the end: the rows the support team works through, newest first.
-- One row per chat (ticket_id, the key for actions in dashboard.yml). The topic is the same keyword match on the guest's
-- first message as Guest Experience; tones are grouped the same way, and only chats ending in a negative mood are kept.
WITH t AS (
  SELECT
    s.ticket_id,
    s.support_agent_id                                                           AS agent,
    TO_DATE(s.created_at)                                                        AS opened,
    element_at(FILTER(s.messages, m -> m.sender = 'user'), 1).message            AS first_message,
    LOWER(element_at(FILTER(s.messages, m -> m.sender = 'user'), 1).message)     AS first_text,
    LOWER(element_at(FILTER(s.messages, m -> m.sender = 'user'), -1).sentiment)  AS last_tone,
    SIZE(s.messages)                                                             AS messages
  FROM samples.wanderbricks.customer_support_logs AS s
)
SELECT
  ticket_id,
  agent,
  opened,
  messages,
  CASE
    WHEN first_text RLIKE 'refund|compensat|cancel'                        THEN 'Refunds and cancellations'
    WHEN first_text RLIKE 'payout|payment|charge|invoice|billing'          THEN 'Payments and payouts'
    WHEN first_text RLIKE 'clean|dirty|trash|stain|pest|smell'             THEN 'Cleanliness'
    WHEN first_text RLIKE 'photo|listing|description|match|misled'         THEN 'Listing accuracy'
    WHEN first_text RLIKE 'log ?in|password|account|verif|sign up|identity' THEN 'Account and sign-in'
    WHEN first_text RLIKE 'change|modify|dates|add .*guests|extend'        THEN 'Changing a booking'
    WHEN first_text RLIKE 'book|reserv|confirm|double'                     THEN 'Booking problems'
    WHEN first_text RLIKE 'secur|safety|emergency|suspicious|camera'       THEN 'Safety and security'
    WHEN first_text RLIKE 'wi-?fi|internet|kitchen|stove|amenit|broken'    THEN 'Amenities and Wi-Fi'
    WHEN first_text RLIKE 'host|check-?in|check-?out|key|access|noise|neighbo' THEN 'Host and stay'
    WHEN first_text RLIKE 'japan|language|translat|local'                  THEN 'Travel help'
    ELSE 'Other'
  END AS topic,
  last_tone,
  LEFT(first_message, 280) AS first_message
FROM t
WHERE last_tone NOT IN ('neutral', 'positive', 'friendly', 'optimistic', 'agreeable', 'aggreeable', 'caring', 'helpful',
                        'sincere', 'trying to difuse tension')
ORDER BY opened DESC, ticket_id
