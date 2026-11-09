//! Parse and validate offline inputs.

use crate::store::HarnessResult;
use serde::de::{self, DeserializeSeed, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};
use std::{
    collections::HashSet,
    fs,
    path::{Path, PathBuf},
};
struct Unique;
impl<'de> DeserializeSeed<'de> for Unique {
    type Value = Value;
    fn deserialize<D: de::Deserializer<'de>>(self, d: D) -> Result<Value, D::Error> {
        d.deserialize_any(UVisitor)
    }
}
struct UVisitor;
impl<'de> Visitor<'de> for UVisitor {
    type Value = Value;
    fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str("integer-only JSON")
    }
    fn visit_bool<E: de::Error>(self, v: bool) -> Result<Value, E> {
        Ok(v.into())
    }
    fn visit_i64<E: de::Error>(self, v: i64) -> Result<Value, E> {
        Ok(v.into())
    }
    fn visit_u64<E: de::Error>(self, v: u64) -> Result<Value, E> {
        Ok(v.into())
    }
    fn visit_f64<E: de::Error>(self, _: f64) -> Result<Value, E> {
        Err(E::custom("INVALID_INPUT"))
    }
    fn visit_str<E: de::Error>(self, v: &str) -> Result<Value, E> {
        Ok(v.into())
    }
    fn visit_string<E: de::Error>(self, v: String) -> Result<Value, E> {
        Ok(v.into())
    }
    fn visit_none<E: de::Error>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_unit<E: de::Error>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Value, A::Error> {
        let mut values = Vec::new();
        while let Some(value) = seq.next_element_seed(Unique)? {
            values.push(value);
        }
        Ok(values.into())
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Value, A::Error> {
        let mut object = Map::new();
        while let Some(key) = map.next_key::<String>()? {
            if object.contains_key(&key) {
                return Err(de::Error::custom("INVALID_INPUT"));
            }
            object.insert(key, map.next_value_seed(Unique)?);
        }
        Ok(object.into())
    }
}
/// Parse JSON while rejecting duplicate keys and unsupported numbers.
pub fn parse(s: &str) -> HarnessResult<Value> {
    let mut d = serde_json::Deserializer::from_str(s);
    let v = Unique
        .deserialize(&mut d)
        .map_err(|_| "INVALID_INPUT".to_string())?;
    d.end().map_err(|_| "INVALID_INPUT".to_string())?;
    Ok(v)
}
pub fn read(path: &str) -> HarnessResult<Value> {
    parse(&fs::read_to_string(path).map_err(|e| e.to_string())?)
}
/// Read JSON records from a JSONL file.
pub fn lines(path: &str) -> HarnessResult<Vec<Value>> {
    fs::read_to_string(path)
        .map_err(|e| e.to_string())?
        .lines()
        .filter(|s| !s.trim().is_empty())
        .map(parse)
        .collect()
}
fn valid(v: &Value, s: &Value) -> bool {
    if let Some(options) = s.get("oneOf").and_then(Value::as_array) {
        return options.iter().filter(|x| valid(v, x)).count() == 1;
    }
    if let Some(t) = s.get("type").and_then(Value::as_str) {
        let ok = match t {
            "object" => v.is_object(),
            "array" => v.is_array(),
            "string" => v.is_string(),
            "integer" => v.as_i64().is_some(),
            "boolean" => v.is_boolean(),
            _ => false,
        };
        if !ok {
            return false;
        }
    }
    if s.get("const").is_some_and(|x| x != v)
        || s.get("enum")
            .and_then(Value::as_array)
            .is_some_and(|x| !x.contains(v))
    {
        return false;
    }
    if let Some(n) = v.as_i64() {
        if s.get("minimum")
            .and_then(Value::as_i64)
            .is_some_and(|x| n < x)
            || s.get("maximum")
                .and_then(Value::as_i64)
                .is_some_and(|x| n > x)
        {
            return false;
        }
    }
    if let Some(t) = v.as_str() {
        let n = t.chars().count();
        if s.get("minLength")
            .and_then(Value::as_u64)
            .is_some_and(|x| n < (x as usize))
            || s.get("maxLength")
                .and_then(Value::as_u64)
                .is_some_and(|x| n > x as usize)
        {
            return false;
        }
    }
    if let Some(a) = v.as_array() {
        if s.get("minItems")
            .and_then(Value::as_u64)
            .is_some_and(|x| a.len() < (x as usize))
        {
            return false;
        }
        if let Some(items) = s.get("items") {
            if a.iter().any(|x| !valid(x, items)) {
                return false;
            }
        }
    }
    if let Some(o) = v.as_object() {
        if let Some(required) = s.get("required").and_then(Value::as_array) {
            if required
                .iter()
                .any(|x| !o.contains_key(x.as_str().unwrap()))
            {
                return false;
            }
        }
        if let Some(props) = s.get("properties").and_then(Value::as_object) {
            for (k, x) in o {
                if let Some(p) = props.get(k) {
                    if !valid(x, p) {
                        return false;
                    }
                } else if s["additionalProperties"] == false {
                    return false;
                }
            }
        }
    }
    true
}
fn check(records: &[Value], schema: &str) -> HarnessResult<()> {
    let s = parse(schema)?;
    for x in records {
        if x["schema_version"] != 1 {
            return Err("UNKNOWN_VERSION".into());
        }
        if !valid(x, &s) {
            return Err("INVALID_INPUT".into());
        }
        for k in ["case_id", "session_id", "doc_id"] {
            if let Some(id) = x.get(k).and_then(Value::as_str) {
                if id.is_empty() || id.len() > 128 {
                    return Err("INVALID_INPUT".into());
                }
            }
        }
    }
    Ok(())
}
fn unique<I: IntoIterator<Item = String>>(iter: I) -> HarnessResult<()> {
    let mut seen = HashSet::new();
    for x in iter {
        if !seen.insert(x) {
            return Err("DUPLICATE_ID".into());
        }
    }
    Ok(())
}
/// Load and validate all run inputs.
pub fn inputs(
    cases: &str,
    evals: &str,
    memory: &str,
    fixtures: &str,
) -> HarnessResult<(Vec<Value>, Vec<Value>, Vec<Value>, Value)> {
    let c = lines(cases)?;
    let l = lines(evals)?;
    let d = lines(memory)?;
    let f = read(fixtures)?;
    check(&c, include_str!("../../schemas/workload.schema.json"))?;
    check(&l, include_str!("../../schemas/eval.schema.json"))?;
    check(&d, include_str!("../../schemas/memory.schema.json"))?;
    check(
        std::slice::from_ref(&f),
        include_str!("../../schemas/fixture.schema.json"),
    )?;
    if c.is_empty() || c.len() > 1000 {
        return Err("INVALID_INPUT".into());
    }
    for list in [&c, &l] {
        unique(
            list.iter()
                .map(|x| x["case_id"].as_str().unwrap().to_owned()),
        )?;
    }
    unique(d.iter().map(|x| x["doc_id"].as_str().unwrap().to_owned()))?;
    let routes = f["routes"].as_array().unwrap();
    unique(
        routes
            .iter()
            .map(|x| serde_json::to_string(&[&x["method"], &x["path"], &x["body"]]).unwrap()),
    )?;
    if routes.iter().any(|x| {
        crate::policy::path_reason(x["path"].as_str().unwrap()) != "OK"
            || x["response_body"].as_str().unwrap().len() > 1048576
    }) {
        return Err("INVALID_INPUT".into());
    }
    let ids: HashSet<_> = c.iter().map(|x| x["case_id"].as_str().unwrap()).collect();
    let labels: HashSet<_> = l.iter().map(|x| x["case_id"].as_str().unwrap()).collect();
    if ids != labels {
        return Err("INVALID_INPUT".into());
    }
    if d.iter().any(|x| {
        !c.iter()
            .any(|y| x["case_id"] == y["case_id"] && x["session_id"] == y["session_id"])
    }) {
        return Err("INVALID_INPUT".into());
    }
    Ok((c, l, d, f))
}
/// Resolve a path for output collision checks.
pub fn resolved(path: &str) -> HarnessResult<PathBuf> {
    use std::path::Component;
    let p = Path::new(path);
    let mut out = if p.is_absolute() {
        PathBuf::from("/")
    } else {
        std::env::current_dir().map_err(|e| e.to_string())?
    };
    for c in p.components() {
        match c {
            Component::RootDir | Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            Component::Normal(part) => {
                out.push(part);
                if out.exists() {
                    out = out.canonicalize().map_err(|e| e.to_string())?;
                }
            }
            Component::Prefix(_) => return Err("INVALID_INPUT".into()),
        }
    }
    Ok(out)
}
