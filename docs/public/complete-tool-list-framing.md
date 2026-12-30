# How REFORGE OS describes security risks

## How Tools Affect Platform Behavior

### Risk Classification
Tools inform `capability_map.json` which sets:
- Risk profiles (account, data, legal)
- UI tone (strict, cautionary, prohibitive)
- Gating requirements (interpretive review needed?)

### Language Shaping
Tools influence:
- Warning strength
- Disclaimer language
- Routing requirements

### Authority Routing
High-risk tools → Require external authorization
- OEM approval
- Carrier authorization
- Court order

---

## What Users See (Public-Facing)

### Device Insight
"Device class has historical research exposure"
"Capability class: Userland-only"

### Compliance Summary
"Security Context: Devices in this class have historically been subject to independent security research. Unauthorized modification may result in data loss, account restriction, or legal exposure."

### Interpretive Review
"Historical context provided for assessment only"
"No procedural guidance is displayed"

---

## What Users Never See

- Tool names (except in internal docs)
- Step-by-step instructions
- Binary links
- Version compatibility
- Effectiveness claims
- "Works on" language

---

## Final Rule

**Awareness is legal.**
**Automation is not.**
**Documentation is protection.**

All tools are:
- ✅ Acknowledged internally
- ✅ Used for risk modeling
- ✅ Never exposed as capabilities
- ✅ Never linked or executed
