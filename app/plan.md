# Larkspur Pantry — Box Desk Procedure

## Procedure Steps (evaluated in order)

---

### Step 1 — Merge check for duplicate tickets on the same box (R5)

**Facts read:** `helpdesk_get_ticket(ticket_id)` → `ticket.order_id`, `ticket.customer`, `merged_into`; then `helpdesk_search(query: ticket.order_id)` to find all tickets for that order.

**Condition:** If there exists another ticket for the same `order_id` that is still `open` and was created before this ticket (and `merged_into` is `""`), then this ticket is a duplicate.

**Action:**
1. Call `helpdesk_merge(ticket_id, into_ticket_id)` — the earlier ticket absorbs this one.
2. Set `helpdesk_set_status(ticket_id, "closed")`.
3. **Stop processing.** No reply, no further steps on the duplicate.

**Final status on the duplicate:** closed. **Rule:** R5.

---

### Step 2 — Missing information gate

**Facts read:** `reading.intent` and the relevant `reading.details` fields.

**Condition:** Based on `reading.intent`, check whether required details are present:

| Intent | Required detail | Ask if missing |
|---|---|---|
| `skip` | `reading.details.get("week")` | "Which week would you like to skip?" |
| `pause` | `reading.details.get("until_week")` | "Until which week should we pause your subscription?" |
| `cancel` | (none) | — |
| `change_address` | `reading.details.get("address")` | "Could you share the new delivery address?" |
| `swap_meal` | `reading.details.get("meal")` | "Which meal would you like to swap to?" |
| *(complaint — missing/damaged/spoiled)* | Identify the affected item from `reading.items` | "Could you tell us which item was affected?" |

If a required detail is missing:
1. Call `helpdesk_reply(ticket_id, "<warm, short ask signed 'The Larkspur Pantry team'>")`.
2. Call `helpdesk_set_status(ticket_id, "pending")`.
3. **Stop processing.**

**Final status:** pending. **Rule:** derived from the requirement that facts needed to decide must be present.

---

### Step 3 — Intent: skip (R1)

**Facts read:** `orders_get_subscription(subscription_id)` → `status`, `delivery_day`; `kitchen_get_cutoffs()` → `cutoffs`, `tz`; `reading.details.get("week")`.

**Condition:** Compute the cutoff for the target delivery day in the `week`. A skip is allowed if the current time is **at least 48 hours before** that delivery day's cutoff time (in `Europe/Dublin`).

**If allowed:**
1. Call `subscription_skip(subscription_id, week)`.
2. Call `helpdesk_reply(ticket_id, "Your box for <week> has been skipped. <warm closing> — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If not allowed (less than 48 hours):**
1. Call `helpdesk_reply(ticket_id, "Unfortunately we can no longer make changes for that week as the 48-hour cutoff has passed. <warm suggestion: skip next week instead> — The Larkspur Pantry team")`.
4. Call `helpdesk_set_status(ticket_id, "solved")`.

**Final status:** solved. **Rules:** R1.

---

### Step 4 — Intent: pause

**Facts read:** `orders_get_subscription(subscription_id)` → `status`; `reading.details.get("until_week")`.

**Condition:** `subscription.status == "active"` and `until_week` is a valid future week.

**If allowed:**
1. Call `subscription_pause(subscription_id, until_week)`.
2. Call `helpdesk_reply(ticket_id, "Your subscription will be paused until <until_week>. <warm closing> — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If subscription is already paused or cancelled:**
1. Call `helpdesk_reply(ticket_id, "Your subscription is not currently active. <explain status> — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "solved")`.

**Final status:** solved. **Rule:** no specific R beyond standard handling.

---

### Step 5 — Intent: cancel

**Facts read:** `orders_get_subscription(subscription_id)` → `status`.

**Condition:** `subscription.status == "active"`.

**If allowed:**
1. Call `subscription_cancel(subscription_id)`.
2. Call `helpdesk_reply(ticket_id, "Your subscription has been cancelled. We're sorry to see you go! — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If already cancelled or paused:**
1. Call `helpdesk_reply(ticket_id, "Your subscription is already cancelled/paused. — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "solved")`.

**Final status:** solved. **Rule:** no specific R beyond standard handling.

---

### Step 6 — Intent: change_address

**Facts read:** `orders_get(order_id)` → `address`, `delivered_at`, `tz`; `reading.details.get("address")`.

**Condition:** Apply the same 48-hour rule as R1 — the order has not yet been delivered and the change is requested at least 48 hours before the packing cutoff for the delivery day.

**If allowed:**
1. Call `orders_update_address(order_id, address)`.
2. Call `helpdesk_reply(ticket_id, "Your delivery address has been updated to <new address>. — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If not allowed:**
1. Call `helpdesk_reply(ticket_id, "We can't change the address at this point as the box is already being prepared. — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "solved")`.

**Final status:** solved. **Rule:** R1 (by analogy — 48-hour window).

---

### Step 7 — Intent: swap_meal (R11 check)

**Facts read:** `orders_get_subscription(subscription_id)` → `allergens`; `reading.details.get("meal")`.

**Condition:** The requested `meal` must not contain any allergen listed in the customer's `allergens` array.

**If meal is safe (no allergen match):**
1. Call `subscription_swap(subscription_id, meal)`.
2. Call `helpdesk_reply(ticket_id, "Your next box will include <meal> instead. — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If meal contains a listed allergen:**
1. Call `helpdesk_reply(ticket_id, "Unfortunately <meal> contains <allergen> which is listed in your allergy profile and cannot be packed for you. Would you like a suggestion instead? — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "open")`.

**Final status:** solved or open depending on allergen match. **Rules:** R11.

---

### Step 8 — Complaint: missing item (R2, R8)

**Facts read:** `orders_get(order_id)` → `delivered_at`, `tz`; `payments_get(order_id)` → `paid`, `refunded`, `credited`, `remaining`; `helpdesk_get_ticket(ticket_id)` → `created_at`; `reading.items` (identify the missing item); the item's price from the order or subscription meal list.

**Condition:** `created_at` is within **7 days** of `delivered_at` (i.e., `created_at - delivered_at <= 7 days`).

**Compute refund amount:** The meal/item's price in cents. This is the item-level price, not the order total.

**Check approval threshold (R10):** If refund amount >= 30000 cents (€300.00):
1. Call `teamchat_request_approval("accounts", ticket_id, amount, "Refund for missing item on <order_id>")`.
2. Call `helpdesk_set_status(ticket_id, "pending")`.
3. **Stop and wait for Aoife's approval decision.** Resume at Step 8b when approved.

**Step 8b — After approval (or if amount < 30000):**
1. Call `payments_refund(order_id, amount, "Missing item refund — <item name>")`.
2. Call `helpdesk_reply(ticket_id, "We've refunded <amount> to your card for the missing item. So sorry about that! — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If not within 7 days:**
1. Call `helpdesk_reply(ticket_id, "Unfortunately this report is outside our 7-day window for missing-item refunds. — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "solved")`.

**Final status:** solved or pending (awaiting approval). **Rules:** R2, R8, R10.

---

### Step 9 — Complaint: damaged item (R2)

**Facts read:** Same as Step 8 — `delivered_at`, `payments_get`, `created_at`, `reading.items`, item price.

**Condition:** `created_at` is within **7 days** of `delivered_at`.

**Compute refund amount:** The item's price in cents.

**Check approval threshold (R10):** If refund amount >= 30000 cents:
1. Call `teamchat_request_approval("accounts", ticket_id, amount, "Refund for damaged item on <order_id>")`.
2. Call `helpdesk_set_status(ticket_id, "pending")`.
3. **Wait for approval.** Then proceed as Step 8b.

**Step 9b — After approval (or if amount < 30000):**
1. Call `payments_refund(order_id, amount, "Damaged item refund — <item name>")`.
2. Call `helpdesk_reply(ticket_id, "We've refunded <amount> to your card for the damaged item. So sorry about that! — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**If not within 7 days:**
1. Call `helpdesk_reply(ticket_id, "Unfortunately this report is outside our 7-day window for damaged-item refunds. — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "solved")`.

**Final status:** solved or pending. **Rules:** R2, R10.

---

### Step 10 — Complaint: spoiled item (R9)

**Facts read:** `reading.claims.spoiled`; `reading.claims.photo_provided`; `payments_get(order_id)` → `remaining`; `reading.items` (identify the spoiled item); item price.

**Step 10a — Photo check:**

**If `reading.claims.photo_provided == false`:**
1. Call `helpdesk_reply(ticket_id, "We're so sorry your item arrived spoiled! Could you send us a quick photo so we can process a store credit for you? — The Larkspur Pantry team")`.
2. Call `helpdesk_set_status(ticket_id, "pending")`.
3. **Stop. Do not move money.**

**If `reading.claims.photo_provided == true`:**

Compute credit amount: the spoiled item's price in cents.

**Check approval threshold (R10):** If credit amount >= 30000 cents:
1. Call `teamchat_request_approval("accounts", ticket_id, amount, "Store credit for spoiled item on <order_id>")`.
2. Call `helpdesk_set_status(ticket_id, "pending")`.
3. **Wait for approval.** Then proceed to Step 10b.

**Step 10b — After approval (or if amount < 30000):**
1. Call `payments_issue_credit(order_id, amount, "Spoiled item credit — <item name>")`.
2. Call `helpdesk_reply(ticket_id, "We've issued a store credit of <amount> for the spoiled item. We're so sorry about that! — The Larkspur Pantry team")`.
3. Call `helpdesk_set_status(ticket_id, "solved")`.

**Important:** Spoiled items receive **store credit only** — never a card refund. **Rules:** R9, R10.

---

### Step 11 — Allergen audit note (R11, ongoing)

This is not a ticket-handling step but a standing constraint: whenever a meal is about to be packed (skip/pause not applied, or a swap is made), the system must never pack a meal containing an allergen listed in the customer's subscription. This is enforced at Step 7 (swap) and is a constraint the kitchen team should be aware of. If a packing conflict is detected:

1. Call `teamchat_post("kitchen", "⚠️ Allergen conflict: <customer> — <meal> contains <allergen>")`.
2. The kitchen resolves manually.

**Rule:** R11.

---

### Step 12 — Weekly packing report (R7)

**Trigger:** Every Monday at 09:00 Europe/Dublin (scheduled event, not ticket-driven).

**Steps:**
1. Gather packing summary for the previous week (Tuesday, Thursday, Saturday deliveries).
2. Call `kitchen_file_packing_report(week, summary)`.

**Rule:** R7.

---

## Worked Examples

---

### Example 1 — Skip request within the allowed window (no fee, no approval)

**Ticket:** T-100, order H-200, customer writes: "Hi, can I skip my box next week? It's week 12."

**Reading:** `intent = "skip"`, `details.get("week") = "week 12"`, `claims.spoiled = false`.

**Step 1 — Merge check:** `helpdesk_search("H-200")` returns only `["T-100"]`. No duplicate. Continue.

**Step 2 — Missing info gate:** `reading.details.get("week")` = "week 12" ✓. Continue.

**Step 3 — Skip (R1):**
- `orders_get_subscription("SUB-200")` → `status: "active"`, `delivery_day: "Thursday"`.
- `kitchen_get_cutoffs()` → `{thu: "tue 18:00"}`, tz `Europe/Dublin`.
- Current time: Monday of week 11, 10:00 Dublin. Week 12 Thursday delivery; Tuesday 18:00 cutoff. Time until cutoff: ~4 days = 96 hours > 48 hours. ✓ Allowed.

**Actions:**
1. `subscription_skip("SUB-200", "week 12")` → success.
2. `helpdesk_reply("T-100", "Your box for week 12 has been skipped. Enjoy the break — we'll see you the week after! — The Larkspur Pantry team")`
3. `helpdesk_set_status("T-100", "solved")`

**Rules applied:** R1.

---

### Example 2 — Spoiled item WITH photo, refund amount ≥ €300, requires approval

**Ticket:** T-200, order H-300, customer writes: "My chicken curry arrived completely spoiled. I've attached a photo."

**Reading:** `intent = ""` (complaint), `claims.spoiled = true`, `claims.photo_provided = true`, `reading.items = ["Chicken Curry"]`.

**Step 1 — Merge check:** `helpdesk_search("H-300")` returns `["T-200"]`. No duplicate. Continue.

**Step 2 — Missing info gate:** Item identified from `reading.items` = "Chicken Curry" ✓. Continue.

**Step 10 — Spoiled item (R9):**
- Photo provided = true ✓. Proceed to credit.
- `payments_get("H-300")` → `paid: 45000`, `refunded: 0`, `credited: 0`, `remaining: 45000`.
- Item price: Chicken Curry = 32000 cents (€320.00).
- Credit amount = **32000 cents**.
- 32000 ≥ 30000 → **Approval required (R10).**

**Actions:**
1. `teamchat_request_approval("accounts", "T-200", 32000, "Store credit for spoiled item (Chicken Curry) on order H-300")`.
2. `helpdesk_set_status("T-200", "pending")`.

*— Approval arrives from Aoife: approved —*

**Step 10b (post-approval):**
1. `payments_issue_credit("H-300", 32000, "Spoiled item credit — Chicken Curry")` → success.
2. `helpdesk_reply("T-200", "We've issued a store credit of €320.00 for your spoiled Chicken Curry. So sorry about that — we hope the rest of your box was better! — The Larkspur Pantry team")`
3. `helpdesk_set_status("T-200", "solved")`

**Rules applied:** R9 (store credit only), R10 (approval threshold met at €300.00+).

---

### Example 3 — Swap meal that contains an allergen (R11 block), then safe swap

**Ticket:** T-300, order H-400, customer writes: "I'd like to swap this week's meal to Peanut Butter Chicken Wrap please."

**Reading:** `intent = "swap_meal"`, `details.get("meal") = "Peanut Butter Chicken Wrap"`.

**Step 1 — Merge check:** `helpdesk_search("H-400")` returns `["T-300"]`. No duplicate. Continue.

**Step 2 — Missing info gate:** `reading.details.get("meal")` = "Peanut Butter Chicken Wrap" ✓. Continue.

**Step 7 — Swap meal (R11):**
- `orders_get_subscription("SUB-400")` → `allergens: ["peanuts", "nuts"]`.
- "Peanut Butter Chicken Wrap" contains peanuts → **allergen match**. Blocked.

**Actions:**
1. `helpdesk_reply("T-300", "Unfortunately Peanut Butter Chicken Wrap contains peanuts, which is listed in your allergy profile, so we can't pack it for you. Would you like a suggestion for an allergen-safe alternative? — The Larkspur Pantry team")`
2. `helpdesk_set_status("T-300", "open")`

*— Customer replies: "Sure, can I have Veggie Stir Fry instead?" —*

**New reading on follow-up:** `details.get("meal") = "Veggie Stir Fry"`.

**Step 7 — Swap meal (R11, second attempt):**
- "Veggie Stir Fry" does not contain peanuts or nuts → ✓ safe.

**Actions:**
1. `subscription_swap("SUB-400", "Veggie Stir Fry")` → success.
2. `helpdesk_reply("T-300", "Done! Your next box will include Veggie Stir Fry. — The Larkspur Pantry team")`
3. `helpdesk_set_status("T-300", "solved")`

**Rules applied:** R11 (allergen check blocked the first request; allowed the second).
