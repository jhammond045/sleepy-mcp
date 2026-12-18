//! Narrow, lossless-by-default edits for Codex tables. Every line is classified structurally
//! (headers and keys are parsed as TOML keys, dotted or quoted); anything that could define a
//! server, its command or its environment in a form this editor does not understand is refused
//! instead of being round-tripped through a JSON model or silently skipped.
use crate::{decode, wrap::one, Opts};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
const UNSUPPORTED:&str="unsupported TOML syntax (use simple [mcp_servers.NAME] tables and single-line JSON strings/arrays)";

fn uncomment(line: &str) -> &str {
    let mut quote = None;
    let mut escaped = false;
    for (i, c) in line.char_indices() {
        if escaped {
            escaped = false;
        } else if quote == Some('"') && c == '\\' {
            escaped = true;
        } else if quote == Some(c) {
            quote = None;
        } else if quote.is_none() {
            if c == '#' {
                return &line[..i];
            }
            if c == '"' || c == '\'' {
                quote = Some(c);
            }
        }
    }
    line
}

/// Byte offsets of `sep` outside quoted strings.
fn unquoted(s: &str, sep: char) -> Vec<usize> {
    let (mut quote, mut escaped, mut at) = (None, false, vec![]);
    for (i, c) in s.char_indices() {
        if escaped {
            escaped = false;
        } else if let Some(q) = quote {
            if q == '"' && c == '\\' {
                escaped = true;
            } else if c == q {
                quote = None;
            }
        } else if c == '"' || c == '\'' {
            quote = Some(c);
        } else if c == sep {
            at.push(i);
        }
    }
    at
}

/// A bare, basic-string or literal-string TOML key.
fn toml_key(k: &str) -> Option<String> {
    let k = k.trim();
    if k.starts_with('"') {
        decode(k.as_bytes()).ok()?.as_str().map(String::from)
    } else if k.len() >= 2 && k.starts_with('\'') && k.ends_with('\'') {
        let inner = &k[1..k.len() - 1];
        (!inner.contains('\'')).then(|| inner.to_string())
    } else if !k.is_empty()
        && k.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c))
    {
        Some(k.to_string())
    } else {
        None
    }
}

/// The parts of a dotted key such as `mcp_servers . "a.b" .env`.
fn dotted(k: &str) -> Option<Vec<String>> {
    let mut parts = vec![];
    let mut start = 0;
    for i in unquoted(k, '.').into_iter().chain([k.len()]) {
        parts.push(toml_key(&k[start..i])?);
        start = i + 1;
    }
    Some(parts)
}

/// A `key = value` line: the key's parts and the value as written.
fn assignment(code: &str) -> Option<(Vec<String>, &str)> {
    let eq = *unquoted(code, '=').first()?;
    Some((dotted(&code[..eq])?, &code[eq + 1..]))
}

/// Brackets opened minus closed outside strings: a multi-line array or table continues while > 0.
fn depth(code: &str) -> i64 {
    let opened = unquoted(code, '[').len() + unquoted(code, '{').len();
    let closed = unquoted(code, ']').len() + unquoted(code, '}').len();
    opened as i64 - closed as i64
}

/// Keys and raw values of a single-line inline table such as `{ A = "1", "B" = 'x,y' }`; a dotted
/// key is refused.
fn inline_pairs(v: &str) -> Option<Vec<(String, &str)>> {
    let inner = v.trim().strip_prefix('{')?.strip_suffix('}')?;
    let (mut quote, mut escaped, mut depth, mut start) = (None, false, 0i32, 0);
    let mut parts = vec![];
    for (i, c) in inner.char_indices() {
        if escaped {
            escaped = false;
        } else if let Some(q) = quote {
            if q == '"' && c == '\\' {
                escaped = true;
            } else if c == q {
                quote = None;
            }
        } else {
            match c {
                '"' | '\'' => quote = Some(c),
                '{' | '[' => depth += 1,
                '}' | ']' => depth -= 1,
                ',' if depth == 0 => {
                    parts.push(&inner[start..i]);
                    start = i + 1;
                }
                _ => {}
            }
        }
    }
    parts.push(&inner[start..]);
    parts
        .into_iter()
        .filter(|s| !s.trim().is_empty())
        .map(|s| {
            let eq = *unquoted(s, '=').first()?;
            Some((toml_key(&s[..eq])?, &s[eq + 1..]))
        })
        .collect()
}

/// A single-line TOML string: a literal `'...'`, or a basic `"..."` read as JSON (a TOML-only form
/// such as `\e`, `\UXXXXXXXX` or a raw tab gives None, as does any other kind of value).
fn toml_string(raw: &str) -> Option<String> {
    let v = raw.trim();
    if v.len() >= 2 && v.starts_with('\'') && v.ends_with('\'') {
        let inner = &v[1..v.len() - 1];
        return (!inner.contains('\'')).then(|| inner.to_string());
    }
    if !v.starts_with('"') {
        return None;
    }
    decode(v.as_bytes()).ok()?.as_str().map(String::from)
}

/// Codex (toml_edit) writes arrays as `["a", "b"]`; match it so an unwrap restores the bytes.
fn toml_value(v: &Value) -> String {
    match v.as_array() {
        Some(a) => format!(
            "[{}]",
            a.iter()
                .map(|x| x.to_string())
                .collect::<Vec<_>>()
                .join(", ")
        ),
        None => v.to_string(),
    }
}

/// One `[mcp_servers.NAME]` table's lines (every one a single-line `key = value`, checked when
/// classifying), with its `[mcp_servers.NAME.env]` keys and raw values.
#[allow(clippy::too_many_arguments)]
fn table(
    lines: &mut [String],
    name: &str,
    env_table: &[(String, String)],
    o: &Opts,
    launcher: &str,
    undo: bool,
    notes: &mut Vec<String>,
) -> Result<(), String> {
    let mut obj = json!({});
    let mut env: Vec<(String, String)> = env_table.to_vec();
    let mut spans = BTreeMap::new();
    for (i, line) in lines.iter().enumerate() {
        let code = uncomment(line);
        if code.trim().is_empty() {
            continue;
        }
        let (key, raw) = assignment(code).ok_or(UNSUPPORTED)?;
        let [key] = &key[..] else {
            return Err(UNSUPPORTED.into());
        };
        match key.as_str() {
            "url" | "httpUrl" | "sseUrl" | "serverUrl" | "endpoint" => {
                // A remote server: never edited, only reported to a survey.
                one(name, &mut json!({"url": true}), o, launcher, undo, notes);
                return Ok(());
            }
            "env" => env.extend(
                inline_pairs(raw)
                    .ok_or(UNSUPPORTED)?
                    .into_iter()
                    .map(|(k, v)| (k, v.to_string())),
            ),
            "env_vars" => {
                obj["env_vars"] = decode(raw.trim().as_bytes())
                    .ok()
                    .filter(|v| v.as_array().is_some_and(|a| a.iter().all(Value::is_string)))
                    .ok_or_else(|| format!("{name}: env_vars must be a list of names"))?
            }
            "env_file" | "envFile" => obj[key.as_str()] = json!(raw.trim()),
            "command" | "args" | "type" => {
                let v = raw.trim();
                let start = code.len() - raw.trim_start().len();
                if spans
                    .insert(key.clone(), (i, start, start + v.len()))
                    .is_some()
                {
                    return Err(UNSUPPORTED.into());
                }
                obj[key.as_str()] = decode(v.as_bytes()).map_err(|_| UNSUPPORTED)?;
            }
            _ => {}
        }
    }
    // wrap needs only the names. setup's server check also passes the values, as the host would:
    // TOML strings are read, and anything else stays null, which the check leaves out.
    if !env.is_empty() {
        obj["env"] = env
            .iter()
            .map(|(k, raw)| (k.clone(), toml_string(raw).map_or(Value::Null, Value::from)))
            .collect();
    }
    let old = obj.clone();
    one(name, &mut obj, o, launcher, undo, notes);
    if obj == old {
        return Ok(());
    }
    for key in ["command", "args"] {
        if let Some(&(i, a, b)) = spans.get(key) {
            if obj.get(key).is_none() {
                lines[i].clear();
            } else {
                lines[i].replace_range(a..b, &toml_value(&obj[key]));
            }
        } else if key == "args" {
            let line = &mut lines[spans["command"].0];
            let eol = if line.ends_with("\r\n") { "\r\n" } else { "\n" };
            if !line.ends_with('\n') {
                line.push('\n');
            }
            line.push_str(&format!("args = {}{eol}", toml_value(&obj[key])));
        }
    }
    Ok(())
}

/// Where a line sits.
#[derive(Clone, PartialEq)]
enum Scope {
    Root,
    /// `[mcp_servers]` itself: a key there could define a server inline, so none is accepted.
    Servers,
    Server(String),
    Env(String),
    /// Any other table, or a server's other sub-table: it cannot define a server's launch.
    Other,
}

pub fn rewrite(
    raw: &[u8],
    o: &Opts,
    launcher: &str,
    undo: bool,
    notes: &mut Vec<String>,
) -> Result<Vec<u8>, String> {
    let text = std::str::from_utf8(raw).map_err(|_| UNSUPPORTED)?;
    if text.contains("\"\"\"") || text.contains("'''") {
        return Err(UNSUPPORTED.into());
    }
    let mut lines: Vec<_> = text.split_inclusive('\n').map(String::from).collect();
    // Classify every line first: `[mcp_servers.NAME.env]` may follow NAME's own table.
    let mut env: BTreeMap<String, Vec<(String, String)>> = BTreeMap::new();
    let mut tables: Vec<(usize, usize, String)> = vec![];
    let mut seen = BTreeSet::new();
    let mut scope = Scope::Root;
    let mut open = 0i64;
    for (i, line) in lines.iter().enumerate() {
        let code = uncomment(line);
        let mcp = !matches!(scope, Scope::Root | Scope::Other);
        if open > 0 {
            // Continuation of a multi-line value: only outside the server tables.
            if mcp {
                return Err(UNSUPPORTED.into());
            }
            open += depth(code);
            if open < 0 {
                return Err(UNSUPPORTED.into());
            }
            continue;
        }
        let t = code.trim();
        if t.is_empty() {
            continue;
        }
        if let Some(head) = t.strip_prefix('[') {
            let (array, inner) = match head.strip_prefix('[') {
                Some(r) => (true, r.strip_suffix("]]")),
                None => (false, head.strip_suffix(']')),
            };
            let parts = inner.and_then(dotted).ok_or(UNSUPPORTED)?;
            if let Some(last) = tables.last_mut() {
                if scope == Scope::Server(last.2.clone()) {
                    last.1 = i;
                }
            }
            scope = match (array, parts.first().map(String::as_str), &parts[1..]) {
                (_, Some("mcp_servers"), _) if array => return Err(UNSUPPORTED.into()),
                (_, Some("mcp_servers"), []) => Scope::Servers,
                (_, Some("mcp_servers"), [n]) => {
                    if n.is_empty() || !seen.insert(n.clone()) {
                        return Err(UNSUPPORTED.into());
                    }
                    tables.push((i + 1, lines.len(), n.clone()));
                    Scope::Server(n.clone())
                }
                (_, Some("mcp_servers"), [n, e]) if e == "env" => Scope::Env(n.clone()),
                (_, Some("mcp_servers"), [_, e, ..]) if e == "env" => {
                    return Err(UNSUPPORTED.into())
                }
                _ => Scope::Other,
            };
            continue;
        }
        let (key, value) = assignment(code).ok_or(UNSUPPORTED)?;
        match &scope {
            Scope::Root if key[0] == "mcp_servers" => return Err(UNSUPPORTED.into()),
            Scope::Servers => return Err(UNSUPPORTED.into()),
            Scope::Server(_) if key.len() > 1 => return Err(UNSUPPORTED.into()),
            Scope::Env(n) => match &key[..] {
                [k] => env
                    .entry(n.clone())
                    .or_default()
                    .push((k.clone(), value.to_string())),
                _ => return Err(UNSUPPORTED.into()),
            },
            _ => {}
        }
        open = depth(value);
        if open < 0 || (open > 0 && !matches!(scope, Scope::Root | Scope::Other)) {
            return Err(UNSUPPORTED.into());
        }
    }
    if open != 0 || seen.is_empty() {
        return Err(UNSUPPORTED.into());
    }
    for (start, end, name) in tables {
        let keys = env.get(&name).cloned().unwrap_or_default();
        table(
            &mut lines[start..end],
            &name,
            &keys,
            o,
            launcher,
            undo,
            notes,
        )?;
    }
    Ok(lines.concat().into_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inline_tables() {
        let keys = |v| inline_pairs(v).map(|p| p.into_iter().map(|(k, _)| k).collect::<Vec<_>>());
        assert_eq!(
            keys(r#"{ A = "1", "B.C" = 'x,y', 'D' = { e = [1, 2] } }"#),
            Some(vec!["A".into(), "B.C".into(), "D".into()])
        );
        assert_eq!(keys("{}"), Some(vec![]));
        assert_eq!(keys("{ a.b = 1 }"), None);
        let pairs = inline_pairs(r#"{ A = "x\"y", B = 'c:\d', C = 3, D = "\e" }"#).unwrap();
        let values: Vec<_> = pairs.iter().map(|(_, v)| toml_string(v)).collect();
        assert_eq!(
            values,
            [Some("x\"y".into()), Some("c:\\d".into()), None, None]
        );
        assert_eq!(toml_value(&json!(["a", "b"])), r#"["a", "b"]"#);
    }
    #[test]
    fn keys() {
        assert_eq!(
            dotted(r#" mcp_servers . "a.b" .'c' "#),
            Some(vec!["mcp_servers".into(), "a.b".into(), "c".into()])
        );
        assert_eq!(dotted("a..b"), None);
        assert_eq!(depth(r#"x = ["[", {a = 1}"#), 1);
    }
    #[test]
    fn comments() {
        assert_eq!(uncomment("args = [\"a#b\"] # note"), "args = [\"a#b\"] ");
        assert!(rewrite(
            b"[mcp_servers.a]\ncommand = \"npx\"\nargs = [\n",
            &Opts::default(),
            "x",
            false,
            &mut vec![]
        )
        .is_err());
    }
}
