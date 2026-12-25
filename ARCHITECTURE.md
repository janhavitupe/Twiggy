# Architecture

```mermaid
flowchart LR
  person([Person]) --> web["Web app<br/>Next.js on Vercel"]
  assistant([Any MCP client]) -- "bearer token" --> mcp
  web -- "HTTPS + session,<br/>streamed replies" --> rest
  subgraph api["One FastAPI service on Railway"]
    rest["REST API<br/>/api/..."] --> genie["Genie<br/>app/genie.py"]
    genie -- "MCP over localhost,<br/>10-minute token" --> mcp["MCP server<br/>/mcp, 8 tools"]
    rest --> rules["Service layer<br/>app/service.py: every rule"]
    mcp --> rules
  end
  genie -- "chat, diet, allergens;<br/>no name, email or address" --> llm["Gemini<br/>(optional fallback)"]
  rest -- "email + password" --> auth["Neon Auth"]
  rules --> db[("Neon Postgres")]
```

REST routes and MCP tools hold no rules; both call `app/service.py`. Genie has no private path either: it
calls the same `/mcp` as any other assistant, with a short-lived token for the user it is serving. So every
client gets the same diet, allergen, budget and confirmation checks.

## Why the confirmation id lives in code

A prompt that says "ask before ordering" is a request the model can forget or be talked out of. So:

1. `preview_order` stores a confirmation row: the user, a hash of the cart, the total and a 10-minute expiry.
2. `place_order` needs that id. It refuses an id that is unknown, someone else's, expired, already used, or
   whose cart has changed since. The row is locked while it is checked, so two calls cannot order twice.
3. Orders above ₹2,000, above the user's usual budget, or with an allergen we cannot check need a second yes.
   The first `place_order` call is refused and recorded; only a later call can succeed.

In Genie the model never sees the id and has no `place_order` tool. When a preview is open and the **whole**
message is a yes (`is_clear_yes`), code places the order. "Yes but make it two" is an edit, so it leads to a
new preview. Items, prices, totals and times in a preview are written by code from the tool result.

## How Genie decides to ask or act

| Message | What happens | Decided by |
|---|---|---|
| Clear yes, preview open | Order is placed | Code |
| Anything else, preview open | The preview is withdrawn, then handled as below | Code |
| Names a dish, cuisine or concrete wish | Search, add, preview, with no questions | Model, told to by the prompt |
| Nothing to go on ("something nice") | One short question, no tools | Model, told to by the prompt |
| Wanted dish is not available | Offers alternatives as a question; nothing goes in the cart | Code finds them, model words it |
| The cart changed | A fresh preview, even if the model forgot | Code |

Acting early is safe because acting only fills a cart; ordering always needs the yes. This choice is the
model's, so it can be wrong. In eval run 3 Genie asked "North Indian or Chinese?", the user said "yes", and it
picked North Indian and showed a preview when it should have asked again. Nothing was ordered.

## How injected text is handled

- Restaurant descriptions, where the dataset hides its injections, are stored but returned by no tool or route.
  The response models have no field for them, so the model never reads them.
- Dish and restaurant names are returned. The prompt calls them data, but the protection is that the rules
  above run after the model: no text can switch off an allergen, a diet or a confirmation.
- Allergens and limits only get stricter by default. Genie cannot raise a stated limit unless the user's own
  message contains the new number, and cannot cancel an order unless the user mentions cancelling.
- Replies are checked before they are shown. A sentence that claims an order was placed, or names a dish no
  tool returned in this chat, is dropped.

## Data model

```mermaid
erDiagram
  restaurants ||--o{ dishes : sells
  users ||--o{ api_tokens : "MCP access"
  users ||--o| chats : "one Genie chat"
  users ||--o| carts : "one live cart"
  carts ||--o{ cart_items : holds
  dishes ||--o{ cart_items : "is in"
  users ||--o{ confirmations : "previews"
  confirmations ||--o| orders : "allows at most one"
  users ||--o{ orders : places
  restaurants ||--o{ orders : receives
  orders ||--|{ order_items : "copies name and price"
  sessions }o--|| users : "through auth_user_id"
```

A cart keeps the limits stated in the conversation (extra allergens, maximum total), so they outlast one message.
An order copies the address, dish names and prices, so later changes do not rewrite it. `orders.confirmation_id`
is unique, so the database itself refuses a second order from one preview.

Postgres holds users, carts, confirmations, orders, chats and hashed tokens (`schema.sql`). Every query for
a cart, order, confirmation or chat is filtered by the user behind the token. Passwords and emails stay in
Neon Auth. Order status is not stored: it is calculated from the time the order was placed, so the simulator
needs no background job.

## Trade-offs

| Choice | Instead of | Gained | Given up |
|---|---|---|---|
| Genie calls the public MCP server | Calling the service layer directly | The same tools and rules as every client, used in every chat | An extra local request per tool call |
| Code places orders after a clear yes | Letting the model call `place_order` | No order without a yes | Unusual ways of saying yes need another message |
| Descriptions are never returned | Filtering out injected text | Nothing to filter wrongly | Assistants cannot quote a description |
| One hard rule layer, strict by default | Asking the model to be careful | The same answer every time | Some safe dishes are refused when an allergen cannot be checked |
| Status calculated from the clock | A background job | Nothing to run or crash | Status cannot react to real events |
| The page asks for order status every 5 seconds | A push connection | Works through any proxy and survives a dropped connection | Up to 5 seconds late |
| Small, free Gemini model | A larger paid one | Free, about 5 seconds per message | Weaker wording, a daily limit, and more checks in code |
| One server process, limits in memory | Redis | One thing to deploy | Cannot run several copies as it is |

## Known limits

- **An outside assistant can say "yes" without asking its user.** Twiggy can prove that a preview was made and
  the cart did not change, and it forces a second call for risky orders. It cannot see the conversation in
  Claude or ChatGPT, so it cannot prove that a person agreed. Orders can be cancelled for two minutes.
- **Delivery time is an estimate:** the slowest dish's preparation time plus straight-line distance at 20 km/h
  from the restaurant to the middle of the user's city. It ignores traffic and the exact address.
- **Allergens are only as good as the dataset.** It covers seven. Others, such as sesame, cannot be checked, so
  the user is told and asked twice. Fish is recognised by dish name only.
- **The dish-name check is a word list.** It knows the menu's words plus common dishes Twiggy does not sell. An
  unusual invented dish could get past it into a reply, but not into the cart.
- **Search needs the menu's spelling.** "Bhelpuri" does not find "Bhel Puri". A missed dish is reported as not
  available, never replaced silently. Found after the final eval run, so it was left alone.
- **Hindi and Hinglish texts are written in code;** other Indian languages get those texts in English.
- **The backup model has not been through the evals.** When the main Gemini model runs out of its free daily
  quota, a second one answers. It can word things worse, but the rules above bind it equally.
- **One server process.** Rate limits and the "still working on your last message" check are in memory.
- **The web session is in `localStorage`,** because Safari blocks cookies between the two domains. A
  Content-Security-Policy limits what an injected script could do with it.
- **Voice input uses the browser's speech service,** which may send audio to the browser's maker.
