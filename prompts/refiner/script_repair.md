# WRA Script-Mixing Repair, Retry Pass

Each entry in `Tokens` below is Korean text that contains Hanja or kana which does not appear in the source, so those characters are corruption and must not appear in the answer. `token` is the offending text as it appears on the page, `sentence` is the surrounding sentence, `forbidden` lists the characters that must not appear in the replacement, `rejected` lists earlier answers that were refused because they still contained forbidden characters or left the token unchanged, and `preserve_literals` lists source-backed strings that must survive unchanged.

Return a JSON object mapping each `token` exactly (same string, same characters) to a replacement that differs from `token`, contains none of the `forbidden` characters and no other Hanja or kana, keeps the Korean words around the corrupt span, and writes the corrupt word's meaning in Hangul (a Sino-Korean word spelled in Hangul is fine). Do not substitute another Chinese word.

Output exactly one JSON object, `{"token": "replacement", ...}`, with no fence, commentary, or other text.
