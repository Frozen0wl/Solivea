"""Placeholder patient brain: keyword matching for the demo case.

This only exists so the talk screen can be built and tested end to end.
It will be replaced by the LLM-driven patient.
"""

import random
import re

# Mark, 47, police officer. Burning chest pain after pizza and coffee (GERD).
# Hidden fact: his twin brother had a heart attack last year.
# Each rule: (regex, {difficulty: reply}). "*" is the fallback for any difficulty.
RULES = [
    (r"\bname\b",
     {"*": "Mark. Mark Weber."}),
    (r"\b(old|age|born)\b",
     {"*": "Forty-seven."}),
    (r"\b(what brings|why are you here|problem|complaint|how can i help|what happened)\b",
     {"easy": "I've had this burning pain in my chest since last night. Right behind the breastbone. It started after dinner and it just won't go away.",
      "medium": "I've got this pain in my chest since last night.",
      "hard": "My chest. It's... not great."}),
    (r"\b(when|start|begin|how long)\b",
     {"*": "Last night, around ten. After dinner."}),
    (r"\b(eat|ate|dinner|food|meal|coffee|drink)\b",
     {"easy": "Pizza, a big one, and a large coffee. I was on a late shift, so I ate fast.",
      "*": "Pizza. And coffee."}),
    (r"\b(where|locat|show me|point)\b",
     {"easy": "Right here, behind the breastbone. It sort of burns its way up towards my throat.",
      "*": "Here, in the middle. Behind the breastbone."}),
    (r"\b(arm|jaw|back|radiat|spread|move)\b",
     {"*": "No, not into the arm. More up into my throat."}),
    (r"\b(burn|sharp|pressure|describe|feel like|kind of pain|character)\b",
     {"*": "Burning. Like heartburn, but stronger."}),
    (r"\b(scale|how bad|severe|intens|1 to 10|one to ten)\b",
     {"*": "Maybe a six. It was worse when I lay down."}),
    (r"\b(lie|lying|lay|position|bend)\b",
     {"*": "Lying down makes it worse, yes. Sitting up helps a bit."}),
    (r"\b(breath|breathing|short of)\b",
     {"*": "No, breathing is fine."}),
    (r"\b(sweat|nause|vomit|sick|dizz)\b",
     {"*": "A bit sick to my stomach, but I didn't throw up. No sweating."}),
    (r"\b(medic|pill|tablet|drug|take anything|ibuprofen)\b",
     {"easy": "Ibuprofen for my back, quite a lot lately. I took two yesterday.",
      "medium": "Some ibuprofen. For my back.",
      "hard": "Just painkillers sometimes. Nothing serious."}),
    (r"\b(allerg)\b",
     {"*": "No allergies that I know of."}),
    (r"\b(smok|cigar)\b",
     {"*": "I quit five years ago."}),
    (r"\b(alcohol|beer|wine)\b",
     {"*": "A beer or two at the weekend."}),
    (r"\b(job|work|occupation|do for a living)\b",
     {"*": "I'm a police officer. Lots of night shifts."}),
    (r"\b(family|brother|sister|father|mother|parent|twin|relatives|run in)\b",
     {"easy": "My twin brother had a heart attack last year. Honestly, that's why I came in. I'm scared it's the same thing.",
      "medium": "My twin brother... he had a heart attack last year.",
      "hard": "Family's fine, mostly."}),
    (r"\b(heart attack|heart disease|cardiac|heart problem)\b",
     {"*": "My twin brother had one. Last year. That's... that's why I'm worried."}),
    (r"\b(worr|afraid|scared|concern|anxious)\b",
     {"easy": "Yes. I keep thinking about my brother.",
      "medium": "A bit. I just want to know it's nothing serious.",
      "hard": "I'm fine. I just want it to stop."}),
    (r"\b(before|previous|history|ever had|earlier|operation|surgery)\b",
     {"*": "Heartburn now and then, but never this bad. No operations."}),
    # Greeting last, so "Hello, what brings you here?" answers the question.
    (r"\b(hello|hi|good (morning|afternoon|evening))\b",
     {"easy": "Hello doctor. Thanks for seeing me so quickly.",
      "medium": "Hello.",
      "hard": "Hi."}),
    (r"\b(thank|bye|goodbye|that's all|we're done)\b",
     {"*": "Thank you, doctor."}),
]

FALLBACK = {
    "easy": ["Sorry, could you say that another way?", "I'm not sure what you mean, doctor."],
    "medium": ["Sorry, what do you mean?", "Hm, I don't know."],
    "hard": ["Hm.", "Don't know.", "What?"],
}

HIDDEN_FACT = re.compile(r"twin brother")


# Face/voice emotion for a reply (names match pipeline/assets/faces/mark/*.png).
EMOTIONS = [
    (r"brother|scared|worried", "sad"),
    (r"burn|pain|worse|hurt", "pain"),
    (r"pizza|coffee|beer|ate fast", "embarrassed"),
    (r"thank", "relieved"),
    (r"^(hm|what|don't know)", "frustrated"),
]


def emotion_for(answer: str) -> str:
    a = answer.lower()
    for pattern, emotion in EMOTIONS:
        if re.search(pattern, a):
            return emotion
    return "anxious"


def reply(text: str, difficulty: str) -> tuple[str, str, bool]:
    """Return (reply, emotion, revealed_hidden_fact)."""
    t = text.lower()
    for pattern, answers in RULES:
        if re.search(pattern, t):
            answer = answers.get(difficulty) or answers.get("*") or next(iter(answers.values()))
            return answer, emotion_for(answer), bool(HIDDEN_FACT.search(answer))
    answer = random.choice(FALLBACK.get(difficulty, FALLBACK["medium"]))
    return answer, emotion_for(answer), False
