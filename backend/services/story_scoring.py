"""
Scores answers to personal questions ("Tell me about a time...", "Tell me about
yourself", "Why did you choose...").

The model answers of these questions describe how to answer ("take ownership,
state the lesson learned"), so a real story in the candidate's own words does
not resemble them. Here the answer is checked for the parts a good answer has
(situation, own action, result, lesson), using the words people use for each
part, and for whether it is about the question's topic at all.

Limits: it recognises that a part is present, not whether the story is true or
the action was the right one.
"""
import re
from typing import Callable, Dict, List, Optional, Tuple

_IRREGULAR = (
    "began|bought|brought|built|came|caught|chose|cut|did|drew|felt|found|gave|got|heard|held|kept|"
    "led|left|lost|made|met|paid|put|ran|read|reran|said|sat|saw|sent|set|showed|sold|spent|spoke|stood|split|"
    "taught|thought|told|took|understood|went|won|wrote|rewrote"
)
# Verbs that say how someone felt or what they lacked, not what they did.
_NOT_ACTIONS = (
    "needed|wanted|liked|loved|hated|enjoyed|used|failed|noticed|born|supposed|worried|scared|interested|tired|refused|crashed|"
    "stopped|asked me|told me|gave me|need|speed|indeed|red|bed|shared by|based|skilled|experienced|qualified|hundred|happened"
)
_PAST = rf"(?!(?:{_NOT_ACTIONS})\b)(?:\w{{2,}}ed|{_IRREGULAR})"
_ADVERB = r"(?:(?:\w+ly|also|then|first|just|both|all|even|still|had to|decided to|started to|went and|did) )*"
_FIRST_PERSON_ACTION = re.compile(rf"\b(?:i|we) (?:have |had )?{_ADVERB}(?:{_PAST})\b")
# Any other past verb continues the story ("read the manual, practised ...")
# unless somebody else is doing it.
_OTHERS = r"(?<!\bhe )(?<!\bshe )(?<!\bthey )(?<!\bit )(?<!\bwas )(?<!\bwere )(?<!\bis )(?<!\bare )(?<!\bwho )(?<!\bbeen )(?<!\bbe )(?<!\bget )(?<!\bgot )"
_ANY_ACTION = re.compile(rf"\b{_OTHERS}(?:{_PAST})\b")
_FIRST_PERSON_PAST = re.compile(rf"\b(?:i|we|my \w+|our \w+|me and \w+) (?:\w+ )?{_ADVERB}(?:was|were|had|wanted|{_PAST})\b")

_NUMBER = r"(?:\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh)"
_TIME_OR_PLACE = (
    r"\b(?:once|last \w+|(?:years?|months?|weeks?|days?) (?:ago|back|into)|one (?:day|night|time|evening|morning)|recently|when (?:i|we) (?:was|were|had|joined|started)|"
    r"(?:after|within) (?:\w+ ){1,2}(?:days?|weeks?|months?|years?)|we were|(?:i|we) had|"
    r"(?:in|at|on|for|during) (?:my|our|a|an|the|one) (?:\w+ ){0,3}\w+)\b"
)
_PROBLEM = (
    r"\b(?:problems?|issues?|mistakes?|errors?|wrong|fail\w*|broke|broken|stopped|crash\w*|down|difficult|hard|challeng\w*|deadline|only|nobody|no one|"
    r"disagree\w*|argu\w*|against|refus\w*|resist\w*|did not|was not|were not|could not|wanted|asked me|needed|never|without|"
    r"had to|too|missing|lost|deleted|forgot|complain\w*|angry|upset|confused|worse|bad|worried|risky|danger\w*|crack\w*|expensive|resigned|"
    r"slow|slower than|faster than|more than|less than|times more|new)\b"
)
_RESULT = (
    r"\b(?:in the end|at the end|by the end|finally|eventually|as a result|the result|so (?:he|she|they|it|we|the \w+) (?:\w+ )?(?:agreed|chose|worked|"
    r"accepted|bought|used|passed|got)|success\w*|succeeded|improved|increased|reduced|decreased|dropped|fell|grew|saved|recovered|restored|"
    r"solved|resolved|won|finished|completed|delivered|achieved|passed|collected|reached|closed|signed|approved|on time|early|earlier|came (?:first|second|third)|"
    r"(?:was|were|is|are|became|felt) (?:\w+ ){0,2}(?:happy|satisfied|pleased|better|faster|easier|successful|impressed|solved|fixed|stable|okay|normal)|"
    r"got (?:\w+ ){0,4}(?:better|back|well)|it worked|worked (?:well|fine)|went (?:smoothly|well|live|from|down|up|back)|"
    rf"by half|percent|still us\w+|did not need|(?:without|with no|no) (?:any |further |single )?(?:going|losing|injur\w*|complaints?|problems?|delays?|errors?|issues?)|"
    r"agreed|picked|chose|thanked|appreciated|by (?:friday|monday|the (?:second|third|next|following|end)|evening|morning)|"
    rf"(?:within|in|after|from|to) (?:\w+ )?{_NUMBER} (?:hours?|days?|weeks?|months?|minutes?|percent))\b"
)
_LESSON = (
    r"\b(?:learn(?:ed|t|s)? (?:that|to|from|how|a lot|the)|i learn|taught me|(?:showed|shows) me|lesson|reali[sz]ed?|understood that|since (?:then|that)|from then on|"
    r"from that day|after that (?:day )?(?:i|we|no|every)|(?:and|so|now|but) (?:now )?(?:i|we) (?:now |always |never |first )*(?:always|never|check|ask|keep|divide|write|make|double|test|read|plan|start|do|use|save)|"
    r"now (?:i|we)|i now|(?:i|we) always|next time|never happened|(?:did not|never|not) happen\w*|"
    r"(?:not|never) (?:had|have|seen) (?:the same|that|this|it)\b.{0,20}\bagain|"
    r"(?:made|wrote|added|set up|created) (?:a|an) (?:\w+ ){0,2}(?:checklist|check|rule|test|process|template|alert|alarm|step))\b"
)


def _count(pattern: str) -> Callable[[str], int]:
    compiled = re.compile(pattern)
    return lambda text: len({m.group(0) for m in compiled.finditer(text)})


def _level(count: int, full: int) -> float:
    return min(1.0, count / full)


# --- parts of "Tell me about a time..." -----------------------------------

def _situation(text: str) -> float:
    if not (_FIRST_PERSON_PAST.search(text) or re.search(r"\b(?:once|ago|last \w+|one (?:day|night|time))\b.*\b(?:was|were|\w+ed)\b", text)):
        return 0.0
    return 0.5 * bool(re.search(_TIME_OR_PLACE, text)) + 0.5 * bool(re.search(_PROBLEM, text))


def _own_action(text: str) -> float:
    if not _FIRST_PERSON_ACTION.search(text):
        return 0.0
    return _level(len({m.group(0) for m in _ANY_ACTION.finditer(text)}), 4)


def _result(text: str) -> float:
    """How it ended, so only the second half of the story counts."""
    if not _FIRST_PERSON_PAST.search(text):
        return 0.0
    words = text.split()
    ending = " ".join(words[len(words) // 2:])
    return {0: 0.0, 1: 0.6}.get(_count(_RESULT)(ending), 1.0)


def _lesson(text: str) -> float:
    return 1.0 if re.search(_LESSON, text) and _FIRST_PERSON_PAST.search(text) else 0.0


_SITUATION_PART = ("Situation: say when and where it happened and what the problem was.", _situation)
_ACTION_PART = ("Your action: explain step by step what you did yourself.", _own_action)
_RESULT_PART = ("Result: say how it ended, with a number if you can.", _result)
_LESSON_PART = ("Lesson: say what you learned or what you do differently now.", _lesson)


def _cue(pattern: str, full: int = 1) -> Callable[[str], float]:
    count = _count(pattern)
    return lambda text: _level(count(text), full)


_EXPERIENCE_CUES = (
    r"\b(?:internship|projects?|experience|course|volunteer\w*|part time|freelance|(?:years?|months?) (?:i|at|in|as)|"
    rf"(?:i|we) (?:have |also |then |already )*(?:been \w+ing|{_PAST})|have been \w+ing|i (?:work|teach|handle|run|manage) \w+)\b"
)

# kind -> [(part shown to the candidate, weight, detector)]
PARTS: Dict[str, List[Tuple[str, float, Callable[[str], float]]]] = {
    "experience": [(_SITUATION_PART[0], 0.25, _situation), (_ACTION_PART[0], 0.35, _own_action),
                   (_RESULT_PART[0], 0.30, _result), (_LESSON_PART[0], 0.10, _lesson)],
    "mistake": [(_SITUATION_PART[0], 0.25, _situation), (_ACTION_PART[0], 0.35, _own_action),
                (_LESSON_PART[0], 0.30, _lesson), (_RESULT_PART[0], 0.10, _result)],
    "introduction": [
        ("Who you are now: your current studies or job.", 0.20, _cue(
            r"\b(?:final year|student|studying|study|graduat\w*|degree|bachelors?|masters?|bba|mba|diploma|(?:completed|finished|did) my|currently|have been working|i work (?:as|at|in|for)|working (?:as|at|in|for)|"
            r"i am (?:a|an|in my) \w+|i'm (?:a|an|in my) \w+|years of experience)\b")),
        ("Your most relevant experience and skills.", 0.25, _cue(_EXPERIENCE_CUES, 2)),
        ("One concrete example of something you did.", 0.25, _cue(
            r"\b(?:for example|for instance|(?:i|we) (?:\w+ )?(?:built|made|created|designed|developed|led|managed|organi[sz]ed|wrote|won|"
            r"launched|improved|taught|handled|solved|increased|reduced|started|fixed|sold|helped|trained|completed|tested|ran|set up|was (?:handling|managing|leading|building|responsible))|"
            r"have been (?:working as|teaching|managing|running|building|handling))\b")),
        ("Why you want this role, linked to your skills.", 0.30, _cue(
            r"\b(?:(?:this|the|your) (?:role|job|position|company|team|organi[sz]ation|work)|(?:i )?(?:want|would like|hope) to (?:join|work|grow|bring|use)|"
            r"(?:this|your) \w+ (?:\w+ )?(?:job|role|team|company|product)|interest\w*|i (?:really )?(?:like|love|enjoy)|match\w*|next step|good at|fits?|i can (?:bring|help|add)|kind of work)\b", 2)),
    ],
    "strengths": [
        ("One real strength that fits the job.", 0.25, _cue(r"\b(?:strength|i am (?:very |really |quite )?(?:good|organi[sz]ed|patient|calm|careful|creative|reliable)|good at)\b")),
        ("An example that proves the strength.", 0.25, _cue(
            rf"\b(?:for example|for instance|like when|once|(?:i|we) {_ADVERB}(?:{_PAST}))\b")),
        ("One honest weakness and how it affects you.", 0.20, _cue(
            r"\b(?:my (?:\w+ )?weakness|weakness is|i (?:\w+ )?(?:find it (?:hard|difficult)|struggle|used to|get (?:very |too )?(?:nervous|angry|stressed|impatient)|am not (?:very |so )?good)|(?:hard|difficult) for me|weak (?:point|side|area)|i am weak)\b")),
        ("What you are doing to improve it.", 0.30, _cue(
            r"\b(?:(?:so|and) (?:\w+ ){0,3}i (?:now |have |also |am )*(?:write|ask|check|set|give|speak|started|joined|practi[sc]e\w*|took|taking|use|keep|began|working|trying|learning)|"
            r"getting (?:better|easier)|(?:much|a lot|bit|little) better|so now|now i|i am (?:now )?(?:learning|practi[sc]ing|working on|trying)|(?:joined|started) (?:a|an|to|doing)|better now|improving|i now|to improve|to work on it|working on (?:it|this))\b")),
    ],
    "company": [
        ("Something specific you know about the company.", 0.35, _cue(
            r"\b(?:your (?:\w+ )?(?:product|products|app|apps|website|service|services|customers|clients|values|mission|work|projects?|platform|team)|"
            r"you (?:are|have|run|build|built|make|made|launched|sell|offer|help|work|create|provide|started|keep)|i (?:also )?(?:read|saw|heard|noticed|have been (?:following|using)|researched|use|know)|joined here|works? here)\b", 2)),
        ("Why that matters to you.", 0.20, _cue(
            r"\b(?:i (?:really )?(?:like|love|admire|respect|believe|care|enjoy)|excit\w+|important to me|matters? to me|because i|my values|inspir\w+|impress\w+)\b")),
        ("How your own skills would help them.", 0.25, _cue(
            r"\b(?:i (?:think i |feel i |believe i )?(?:can|could|would|will) (?:help|bring|add|contribute|support|use|be useful)|contribute|my (?:\w+ )?(?:background|degree)|my (?:skills|experience)|"
            r"i (?:have )?(?:worked|built|spent|made|developed|studied)|good at)\b")),
        ("What you want to learn or become there.", 0.20, _cue(r"\b(?:grow|learn|improve|develop my|my goal|career|become|long term|future)\b")),
    ],
    "future": [
        ("A realistic goal for your career.", 0.35, _cue(
            r"\b(?:(?:want|like|hope|plan|see myself|goal|aim)\b.{0,40}\b(?:become|be|being|lead|leading|manage|work|working|senior|expert|manager|specialist))\b")),
        ("The steps and skills that will get you there.", 0.40, _cue(
            r"\b(?:learn\w*|certificate\w*|certification\w*|course|courses|improve|improving|skills?|experience|practi[sc]e|master|masters|training|"
            r"get (?:really |very )?good|first|after that|then|later)\b", 3)),
        ("How the goal fits with this company.", 0.25, _cue(
            r"\b(?:(?:your|this|the) (?:company|team|organi[sz]ation|firm|hospital|school|bank)|with you|do that here|here because|(?:grow|stay) (?:here|with))\b")),
    ],
    "motivation": [
        ("A genuine reason you like this field.", 0.35, _cue(
            r"\b(?:i (?:always |really |also |just )*(?:like|liked|love|loved|enjoy|enjoyed|care|believe|feel|felt)|made me (?:want|feel|happy)|makes me happy|"
            r"interest\w*|passion\w*|curious|fascinat\w*|inspir\w*|excit\w*|satisf\w*|energy|the right (?:job|field)|this is (?:my|the)|"
            r"(?:showed|convinced|taught) me|the reason i|changed my life|i want to (?:be that|help|look after|make))\b")),
        ("What started your interest: a person, moment or project.", 0.30, _cue(
            r"\b(?:when (?:i|my|we) (?:was|were|had|got|made|saw|did|first|started)|i grew up|as a child|since (?:childhood|school)|my (?:\w+ ){0,3}(?:father|mother|"
            r"grandmother|grandfather|uncle|aunt|brother|sister|teacher|cousin|friend|son|daughter)(?:'?s)? \w+|during (?:a|an|my|the)|i (?:saw|noticed|found out)|"
            r"(?:it|this|interest) started|started (?:when|with)|got into|my first|in my|in (?:school|college|university|first|second|third|final)|at (?:school|college|university|a|an|one)|"
            r"(?:i|we) (?:did|made|built) (?:a|an|my)|that day|that's when|part time job|internship)\b")),
        ("What you have already done or learned in it.", 0.25, _cue(_EXPERIENCE_CUES, 2)),
        ("Where you want to take it next.", 0.10, _cue(
            r"\b(?:keep (?:learning|improving|getting)|i (?:want|would like|hope|plan|also want) to \w+|i am planning|i want a|one day|in the future|my goal|long term|grow)\b")),
    ],
}

_KINDS = [
    ("introduction", r"\b(?:tell (?:me|us)|talk) (?:a (?:bit|little) )?about yourself\b|\bintroduce yourself\b"),
    ("strengths", r"\byour (?:\w+ )?(?:strengths?|weakness(?:es)?)\b"),
    ("future", r"\b(?:where do you see yourself|your (?:\w+ )?career goals?)\b"),
    ("company", r"\bwhy (?:do|would) you (?:want|like) to (?:work|join)\b.*\b(?:our|this|us)\b"),
    ("motivation", r"^(?:why (?:did|do|are|would) you (?:choose|want|interested)|what made you (?:choose|want))\b.*"
                   r"\b(?:career|profession|field|study|become|becoming|work in|studying)\b"),
    ("mistake", r"^(?:tell (?:me|us) about|describe|share|give).*\b(?:a time|a situation|when)\b.*\b(?:mistake|failed|failure)\b"),
    ("experience", r"^(?:tell (?:me|us) about|describe|share|give (?:me|us)?).*"
                   r"\b(?:a time|under your watch|you (?:\w+ly )?(?:had|led|made|closed|noticed|received|uncovered|identified|worked|handled|solved|faced)|"
                   r"how did you|what was your role)\b"),
]


def story_kind(question_text: str) -> Optional[str]:
    """Which personal-story question this is, or None for any other question."""
    question = (question_text or "").strip().lower()
    return next((kind for kind, pattern in _KINDS if re.search(pattern, question)), None)


# Similarity to the question of the answer or its closest stretch. A long story
# is on topic when one stretch of it is.
TOPIC_SIM_MIN, TOPIC_SIM_FULL = 0.15, 0.35
WORDS_FOR_FULL_SCORE = 40


DETAIL_CREDIT = 0.45
_CONTRACTIONS = [(r"\bi'm\b", "i am"), (r"n't\b", " not"), (r"'ve\b", " have"), (r"'d\b", " would"), (r"'ll\b", " will"), (r"'re\b", " are"),
                 (r"\b(that|it|there|what|he|she)'s\b", r"\1 is")]


def _normalise(transcript: str) -> str:
    text = transcript.lower().replace("’", "'")
    for pattern, full in _CONTRACTIONS:
        text = re.sub(pattern, full, text)
    return " ".join(re.findall(r"[a-z0-9']+", text))


def _concrete_detail(text: str, words: int) -> float:
    """0-1: how much the candidate tells about things they really did."""
    if not _FIRST_PERSON_ACTION.search(text):
        return 0.0
    return _level(len({m.group(0) for m in _ANY_ACTION.finditer(text)}), 4) * _level(words, 35)


def _topic_credit(kind: str, text: str, similarity: float) -> float:
    credit = max(0.0, min(1.0, (similarity - TOPIC_SIM_MIN) / (TOPIC_SIM_FULL - TOPIC_SIM_MIN)))
    if kind in ("experience", "mistake", "company") and _FIRST_PERSON_ACTION.search(text):
        # Any real story may use words far from the question's.
        credit = max(credit, 0.6)
    return credit


def score_story(kind: str, transcript: str, topic_similarity: float) -> Dict:
    """Same shape as nlp_analyzer._score_against_points."""
    text = _normalise(transcript)
    words = len(text.split())
    parts = PARTS[kind]
    credits = [detector(text) for _, _, detector in parts]
    topic = _topic_credit(kind, text, topic_similarity)
    found = sum(weight * credit for (_, weight, _), credit in zip(parts, credits))
    # Concrete things the candidate did count even where no part was recognised.
    found += (1 - found) * DETAIL_CREDIT * _concrete_detail(text, words)
    coverage = topic * found
    detail = min(1.0, words / WORDS_FOR_FULL_SCORE)
    return {
        # A few sentences cannot tell a whole story, whatever words they use.
        "limit": 30 + 1.5 * words,
        "semantic": 100 * coverage ** 0.8 * (0.5 + 0.5 * detail),
        "coverage": 100 * coverage,
        "relevance": 100 * topic * min(1.0, 0.2 + coverage),
        "completeness": 100 * detail * coverage,
        "points": [{"text": text_, "guide": True, "status": "covered" if c >= 0.75 else "partly" if c > 0 else "missing"}
                   for (text_, _, _), c in zip(parts, credits)],
    }
