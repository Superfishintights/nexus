# Ordering an existing media broker list

Some clients own the tool list. They fetch a namespace, remove operations outside the current profile and classify the remaining effects. These clients never send the query to the shared search service.

[rank.mjs](rank.mjs) sorts the results of that local filter. Apply it only after the broker has checked the namespace, every row and the query. Preserve the original list for a blank query. If a query has no match, keep the broker's normal fallback list and its original miss flag. The helper uses no connections, credentials or persistent state.

The function returns the same row objects, with exactly the same membership. It cannot change a tool's class or authorize a call. Retain the broker's separate permission and confirmation checks on every invocation.

## Example

```js
import { rankAllowedMediaTools } from './rank.mjs';

const selected = matches.length ? matches : tools;
return {
  tools: tokens.length ? rankAllowedMediaTools(selected, String(query)) : selected,
  ...(!matches.length && tools.length ? { queryMiss: true } : {}),
};
```

Run `node --test integrations/media-discovery/rank.test.mjs`. When applying this helper to a deployed broker, use that service's own source. Compare the existing and proposed lists with identical profile settings, including empty queries, denied namespaces and queries that name a forbidden operation. Keep a rollback copy and verify the original service identity and a read after a change.
