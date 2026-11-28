"""Bedside tools: the student measures or examines, the screen shows the result, the patient reacts.

The reading or finding always comes from the case file, never from the LLM, so it is the same
every time (medical consistency). The patient only gets what he would feel ("a cuff squeezes your
arm", "pressure under your breastbone, you wince") and acts that out; he never learns the number.

Tools (small set for the demo): blood_pressure, pulse, oximeter, heart, lungs, abdomen (+ region).
"""

ABDOMEN_REGIONS = {
    "upper_right": "upper right of your belly",
    "upper_middle": "upper middle of your belly, just below the breastbone",
    "upper_left": "upper left of your belly",
    "around_navel": "area around your belly button",
    "lower_right": "lower right of your belly",
    "lower_left": "lower left of your belly",
}

TOOLS = {
    "blood_pressure": {"label": "Blood pressure", "vital": "blood_pressure",
                       "action": "puts a blood pressure cuff on your upper arm and measures",
                       "feel": "The cuff squeezes your arm tightly for a few seconds, then lets go."},
    "pulse": {"label": "Pulse", "vital": "heart_rate",
              "action": "holds two fingers on your wrist and counts your pulse",
              "feel": "Fingers on your wrist for a while; the doctor is quiet, counting."},
    "oximeter": {"label": "Oxygen saturation", "vital": "oxygen_saturation",
                 "action": "clips a small device onto your fingertip",
                 "feel": "A little clip on your finger with a red light. It does not hurt."},
    "heart": {"label": "Listen to the heart", "exam": "heart",
              "action": "listens to your heart with a stethoscope"},
    "lungs": {"label": "Listen to the lungs", "exam": "lungs",
              "action": "listens to your lungs with a stethoscope and asks you to breathe in and out deeply"},
    "abdomen": {"label": "Press on the belly", "exam": "abdomen",
                "action": "presses gently on the {region}"},
}

DEFAULT_FINDINGS = {
    "heart": {"finding": "Regular rhythm, normal heart sounds, no murmurs.", "feel": "The cold stethoscope on your chest."},
    "lungs": {"finding": "Normal breath sounds on both sides, no added sounds.", "feel": "The cold stethoscope on your back."},
    "abdomen": {"finding": "Soft, not tender, no guarding.", "feel": "Just the doctor's hand pressing. No pain."},
}


def catalogue() -> dict:
    """What the frontend shows in the tool bar."""
    return {"tools": [{"id": k, "label": t["label"]} for k, t in TOOLS.items()],
            "abdomen_regions": [{"id": k, "label": v.replace(" of your belly", "").replace("your ", "")}
                                for k, v in ABDOMEN_REGIONS.items()]}


def use(case: dict, tool: str, region: str | None = None) -> dict:
    """-> {"label", "reading" (screen only), "message" (to the patient)}. Raises ValueError."""
    t = TOOLS.get(tool)
    if not t:
        raise ValueError(f"unknown tool {tool!r}")
    exam = case.get("exam") or {}
    if "vital" in t:
        vitals = (case.get("patient_sheet") or {}).get("vitals") or {}
        reading = vitals.get(t["vital"]) or "not recorded for this patient"
        action, feel, label = t["action"], t["feel"], t["label"]
    elif tool == "abdomen":
        if region not in ABDOMEN_REGIONS:
            raise ValueError(f"choose a region: {', '.join(ABDOMEN_REGIONS)}")
        f = (exam.get("abdomen") or {}).get(region) or DEFAULT_FINDINGS["abdomen"]
        reading, feel = f["finding"], f["feel"]
        action = t["action"].format(region=ABDOMEN_REGIONS[region])
        label = f"Belly, {ABDOMEN_REGIONS[region].replace(' of your belly', '').replace('your ', '')}"
    else:
        f = exam.get(t["exam"]) or DEFAULT_FINDINGS[t["exam"]]
        reading, feel, label = f["finding"], f["feel"], t["label"]
        action = t["action"]
    message = f"(Examination: the doctor {action}. What you feel: {feel})"
    return {"tool": tool, "region": region, "label": label, "reading": reading, "message": message}
