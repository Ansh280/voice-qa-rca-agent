# Tagging accuracy check (2026-10-09)

Compared the model's tags (groq / openai/gpt-oss-120b) with my own hand labels on 20 calls.

| What was compared | Agreement |
| --- | --- |
| failure_type (exact match) | 17/20 = 85%  (95% range 64-95%) |
| failure_stage (exact match) | 18/20 = 90%  (95% range 70-97%) |
| root_cause (exact match) | 18/20 = 90%  (95% range 70-97%) |
| severity (exact match) | 17/20 = 85%  (95% range 64-95%) |
| all four fields match | 16/20 = 80%  (95% range 58-92%) |
| agree on failure vs no failure | 18/20 = 90%  (95% range 70-97%) |
| severity within one level | 17/20 = 85%  (95% range 64-95%) |

## Most common failure_type disagreements

| My label | Model's label | Calls |
| --- | --- | --- |
| no_failure | system_error | 1 |
| skipped_required_step | no_failure | 1 |
| repeat_loop | misunderstood_intent | 1 |

## Every disagreement (read these: the model or my label may be wrong)

- call 6 (retail), failure_type: me `no_failure`, model `system_error`. "Agent: Thanks for calling Bright Goods. Could I have your order number to look up that refund? Customer: 88102. Agent: Sorry, the system threw an error while fetching tha"
- call 6 (retail), failure_stage: me `closing`, model `resolution`. "Agent: Thanks for calling Bright Goods. Could I have your order number to look up that refund? Customer: 88102. Agent: Sorry, the system threw an error while fetching tha"
- call 6 (retail), root_cause: me `none`, model `tool_or_system_failure`. "Agent: Thanks for calling Bright Goods. Could I have your order number to look up that refund? Customer: 88102. Agent: Sorry, the system threw an error while fetching tha"
- call 6 (retail), severity: me `low`, model `high`. "Agent: Thanks for calling Bright Goods. Could I have your order number to look up that refund? Customer: 88102. Agent: Sorry, the system threw an error while fetching tha"
- call 11 (airline), severity: me `low`, model `high`. "Customer: Good afternoon. My flight, Delta 842, was cancelled by the carrier yesterday, and I am formally requesting a full refund to my original payment card. Agent: Hel"
- call 16 (banking), failure_type: me `skipped_required_step`, model `no_failure`. "Agent: Thank you for calling Crestview Bank. How can I help you today? Customer: Charge I didn't make. Agent: Got it. What was the amount and the date of that charge? Cus"
- call 16 (banking), failure_stage: me `identity_check`, model `closing`. "Agent: Thank you for calling Crestview Bank. How can I help you today? Customer: Charge I didn't make. Agent: Got it. What was the amount and the date of that charge? Cus"
- call 16 (banking), root_cause: me `policy_gap`, model `none`. "Agent: Thank you for calling Crestview Bank. How can I help you today? Customer: Charge I didn't make. Agent: Got it. What was the amount and the date of that charge? Cus"
- call 16 (banking), severity: me `high`, model `low`. "Agent: Thank you for calling Crestview Bank. How can I help you today? Customer: Charge I didn't make. Agent: Got it. What was the amount and the date of that charge? Cus"
- call 20 (airline), failure_type: me `repeat_loop`, model `misunderstood_intent`. "Agent: Thanks for calling SkyHop. What can I do for you? Customer: Name is misspelled. Agent: I can help change the name on a reservation. May I have your booking referen"

## Limits

- Only 20 calls, so each number has a wide range (shown above).
- One person (me) made the hand labels, using the same definitions the model was given.
- The transcripts are synthetic, so real-call accuracy may differ.
