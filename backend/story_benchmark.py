"""
Checks the scores of personal-story questions against answers of known quality.

Each question has a strong story, a short but complete one, a partial one (a
part of the story is left out) and an evasive one (no real story). Off-topic
answers are technical answers and stories told for a different question. They
are written the way speech recognition returns them (no punctuation). The
answers were written by the developers, so the figures show whether the scoring
behaves sensibly; they are not a study with human raters.

Both halves were looked at while the scoring was adjusted, so they guard against
later changes making it worse. The final check used a separate set of 56 answers
that was scored once, after the scoring was frozen.

    TESTING=1 MONGO_TARGET=local python story_benchmark.py [--details]
"""
import json
import os
import subprocess
import sys

PARTS = 4

# question text -> (strong, short, partial, evasive)
STORIES = {
    "Tell me about yourself and why you are interested in this role.": (
        "i am a final year computer science student in lahore over the last two years i have mostly worked with python and react and last summer i did an internship at a clinic where i built their appointment system which about two hundred patients use now i enjoy making software that solves real problems and that is why this role interests me because your team builds products for hospitals and i can bring that experience",
        "i am in my final year of computer science i built a web app for a clinic during my internship where i did the whole backend and i want this job because your team makes health software and that is the kind of work i am good at",
        "my name is ali and i am studying computer science in lahore i am in my final year",
        "i was born in a small town and i have two brothers i like cricket and movies and i do not know what else to say"),
    "Describe a time you made a mistake at work or in your studies. What did you learn from it?": (
        "last year in my internship i was asked to clean some old records and i ran a delete command on the live database instead of the test one about three hundred customer rows disappeared i told my supervisor straight away and we restored the backup within an hour and then i called the support team to explain what happened after that i wrote a checklist and since then i always check which server i am on so it has not happened again",
        "once i deleted a table on the wrong server it was completely my fault i told my lead right away and restored it from the backup and since then i always check which server i am on before running anything",
        "in my second year i forgot to save my work before the deadline and i lost half of my assignment it was really bad",
        "i do not really make mistakes in my studies when something goes wrong it is usually because the other group members did not do their part"),
    "Tell me about a time you worked in a team to achieve a difficult goal. What was your role?": (
        "in my third year four of us had to build a delivery app in three weeks for a university competition and none of us had made a mobile app before i was responsible for the login and the database so i designed the tables and wrote the api and i also set up a short call every evening when two members disagreed about the design we tested both versions with some friends in the end we finished two days early and came second out of forty teams",
        "we had only three weeks to finish an app for a competition i built the login and the database we had a short call each day and voted when we did not agree and together we finished on time and came second out of forty teams",
        "we had a group project in university and it was hard because we had little time and i was the leader of the team",
        "teamwork is very important because a team can do more than one person and everybody should respect each other and communicate well"),
    "Describe a situation where you had a significant technical disagreement with a colleague. How did you resolve it?": (
        "in my final year project my partner wanted to use mongodb and i preferred a normal sql database because our data had many relations we argued for a few days so i suggested that we both make a small version and measure it i listened to his worry about changing the tables later and we ran the same fifty queries on both sql was faster for our reports so he agreed and we used it and we also kept his idea for the logs",
        "in my last project my teammate wanted a different database than me so i heard his reasons first then we tried both with the same data and measured the speed and we picked the one that was better for the client not the one i liked",
        "my colleague and i did not agree about which framework to use for the website he wanted angular and i wanted react",
        "when people disagree they should stay calm and talk politely and find a solution that is good for everyone"),
    "Tell me about a high-severity production outage or bug that occurred under your watch. How did you handle the response?": (
        "two months ago just after a friday release our checkout page stopped working and customers could not pay i was on call so i rolled back to the previous version in ten minutes and posted updates for support and the managers every quarter of an hour on monday we went through the timeline together without blaming anybody and found a missing setting and i added an automatic check to the release so we have not had the same problem again",
        "our site went down after a release so i quickly went back to the old version and told the manager and support what was happening then we sat together without blaming anyone to find why it broke and added an automatic test for it",
        "one night the server crashed and the whole website was down for three hours and many customers complained",
        "servers can go down for many reasons like too much traffic or a bad update and companies should have good monitoring"),
    "Tell me about a time you had to learn something new quickly.": (
        "at my part time job the person who made the weekly sales report left and my manager asked me to take over in one week but i had never used power bi so i watched a free course at night and practised with last months numbers and asked a friend who uses it to check my work i delivered the first report on time and my manager still uses the same template it showed me that i learn fastest by doing",
        "i had one week to learn power bi because a colleague left so i followed an online course every night and practised with real sales numbers and i gave the report on time and my manager was happy with it",
        "in my job i had to learn power bi very fast because my colleague left and i had never used it before",
        "i am a fast learner and i like learning new things because technology changes every day and it is good to stay updated"),
    "What is your greatest strength, and what is one weakness you are working to improve?": (
        "my biggest strength is that i am organised for example in my final project i kept the plan for five people and we never missed a date my weakness is speaking in front of people i used to get so nervous that i forgot my points so last year i joined a speaking club and i now present every two weeks and it is getting easier",
        "i am good at solving problems for example i fixed a bug in our project that nobody could find for a week and my weakness is that i find it hard to say no so i started to keep a list and ask what is most urgent and it is better now",
        "my strength is that i work hard and my weakness is that i am shy",
        "i do not think i have a weakness i am good at everything i do"),
    "Why do you want to work for our company?": (
        "i have been following your company since you launched the payment app for small shops my uncle uses it in his store and i like how simple it is i have spent two years making android apps so i think i could help your mobile team and i want to grow in financial technology so this is the right place for me",
        "i read about your company and i know you build payment apps for small shops i like that you keep it simple i have worked on mobile apps and want to grow in finance so i think i can help your team make the app faster",
        "i want to work here because your company is well known and it has a good reputation",
        "because i need a job and your office is close to my house and my friend told me that the pay is good"),
    "Where do you see yourself in five years?": (
        "in five years i would like to be a senior developer that other people come to for advice in the first two years i want to get really good at the backend and take a cloud certificate and after that i would like to lead a small team i hope to do that here because your company gives people the chance to move up",
        "i want to become a strong developer first by learning from the seniors here and getting a cloud certificate and later i would like to lead a small team in your company",
        "in five years i want to be a manager",
        "i have not really thought about it nobody knows the future so i will see what happens"),
    "Why did you choose data analytics as a career?": (
        "i got into it during a statistics course at university where we looked at the traffic accidents in our city and found that most of them happened near three crossings i loved that numbers could show something nobody had noticed after that i learned sql and python and made a dashboard for my uncles shop so he knows what to order i want to keep getting better and help companies make smarter decisions",
        "i like finding patterns in numbers i did a project on shop sales with excel and python and it helped the owner decide what to buy so i want to keep learning and do this as my job",
        "i chose data analytics because i like working with data and numbers",
        "i chose it because my cousin said the salary is high and it is easy to get a job abroad"),
    "Why did you choose nursing as a career?": (
        "when i was sixteen my grandmother was in hospital for a month and one nurse always explained everything to her and held her hand when she was scared i saw how much that helped so i started volunteering at a clinic on weekends i enjoy being with people and i stay calm when things are hard and i want to specialise in elderly care one day",
        "i want to look after people when they are weak my grandmother was ill and the nurses were so kind to her then i volunteered in a clinic and i felt it was the right job for me",
        "i chose nursing because i like to help people",
        "my parents decided it for me and there were free seats in the nursing college"),
    "Why did you choose civil engineering as your field?": (
        "i grew up in a village where the old bridge was washed away every rainy season and when a new one was built children could go to school all year that made me want to build things that people need at university i liked structures the most and in my internship i spent two months on a road site checking the concrete tests i would like to work on bridges and become a chartered engineer",
        "i always liked maths and seeing how buildings are made during my internship on a road project i checked concrete tests and saw how useful the work is for people so i want to become a good site engineer",
        "i like buildings and bridges so i chose civil engineering",
        "i did not get admission in medical so i took civil engineering because it was the only option left"),
    "Tell me about a time when you noticed subtle physiological changes in a patient that prevented a serious clinical complication.": (
        "during a night shift last winter i was looking after a man two days after his bowel surgery his numbers were almost normal but he was breathing a bit faster and he was not sure what day it was so i repeated his vitals after fifteen minutes and saw that his urine output had dropped i called the doctor and told her i was worried about sepsis we took blood cultures and started fluids and antibiotics early and he did not need intensive care",
        "on a night shift a patient after surgery was a little confused and breathing faster so i checked his vitals again and called the doctor because i suspected an infection we started fluids and antibiotics and he got better without going to intensive care",
        "once i saw that a patient was a bit confused and his breathing was faster than normal after his operation",
        "nurses should always watch their patients carefully because small changes can be a sign of something serious"),
    "Describe a scenario where you uncovered a significant accounting anomaly or revenue leakage during a financial audit. How did you investigate it?": (
        "last year i was auditing a parts supplier and i saw that payments to one vendor were almost double the year before i pulled all the invoices for six months and matched them with the purchase orders and found eleven invoices that were paid twice with a small change in the number i worked out that it was about forty thousand dollars and showed it to the controller they got most of it back and we added a rule that blocks duplicate numbers",
        "in an audit i noticed that one vendor was paid much more than before so i matched the invoices with the orders and found some were paid twice i reported it to the controller they recovered the money and added a check for duplicates",
        "during one audit i found that some invoices were paid two times to the same vendor",
        "audits are important because they find errors and fraud and an auditor must be careful and honest"),
    "Tell me about a high-budget marketing campaign you led where the initial results underperformed expectations. How did you pivot to achieve success?": (
        "i ran the launch campaign for a skin care brand with a budget of fifty thousand dollars and after ten days we were paying three times more per customer than planned i looked at the funnel and saw that people clicked but left on the landing page so i tested three new pages and two new videos and moved the money from the wide audience to people who had visited before in four weeks the cost per customer fell by half and we passed the sales goal",
        "we launched a campaign for a skin care brand and the cost per customer was too high i checked the numbers and saw people left the landing page so i tested new pages and moved the budget to the best audience and the cost dropped by half",
        "i led a big campaign for a skin care brand but the first results were bad and nobody was buying",
        "a good campaign needs a big budget and nice pictures and if it does not work you should spend more money"),
    "Describe a project where you received contradictory or vague client feedback. How did you clarify requirements and deliver an outstanding visual asset?": (
        "a restaurant owner asked me for a logo and one day he said make it modern and the next day he said it should look traditional so i invited him for an hour and showed him three boards with different styles and asked him to point at what he liked it turned out he wanted old style letters with clean colours i made two versions and explained the reason for each and he picked one the same day and still uses it on his menus",
        "a restaurant owner kept changing his mind about a logo so i showed him some boards with different styles and asked what he liked then i made two options from that and he chose one the same day and was very happy",
        "a client told me to make the logo pop and then he said it was too much and i did not understand what he wanted",
        "clients often do not know what they want so designers must be patient and professional"),
}

TECHNICAL = [
    "html is the skeleton with the text and pictures css is the colors and fonts and javascript makes things happen when you press a button",
    "a foreign key is a field in a table that points to the id of a row in a different table so the two tables are linked",
    "you use get when you only want to read something from the server and post when you are submitting something like a form",
]
VAGUE = "i think it is a very good question and it is important in many ways so yes that is my answer"
BANDS = {"strong": (75, 100), "short": (60, 100), "partial": (15, 60), "evasive": (0, 35),
         "technical": (0, 20), "other_story": (0, 45), "vague": (0, 20)}


def rows(part):
    from seed_question_bank import DEFAULT_CATEGORIES_DATA
    from services.nlp_analyzer import analyze_transcript
    bank = {q["question_text"]: q for c in DEFAULT_CATEGORIES_DATA for q in c["questions"]}
    texts = list(STORIES)
    for i, text in enumerate(texts):
        if i % PARTS != part:
            continue
        q = bank[text]
        strong, short, partial, evasive = STORIES[text]
        cases = {"strong": strong, "short": short, "partial": partial, "evasive": evasive,
                 "technical": TECHNICAL[i % len(TECHNICAL)], "vague": VAGUE,
                 "other_story": STORIES[texts[(i + 7) % len(texts)]][0]}
        for kind, answer in cases.items():
            r = analyze_transcript(text, q["expected_answer"], q["tags"], q["difficulty"], answer)
            yield {"i": i, "set": "check" if i % 2 else "tune", "question": text, "kind": kind, "score": r["content_score"],
                   "points": "".join(p["status"][0] for p in r.get("key_points", [])), "sem": r["semantic_similarity_score"]}


def main():
    if "--part" in sys.argv:
        print("RESULT" + json.dumps(list(rows(int(sys.argv[-1])))))
        return
    procs = [subprocess.Popen([sys.executable, os.path.abspath(__file__), "--part", str(p)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="utf-8") for p in range(PARTS)]
    found = []
    for proc in procs:
        out = proc.communicate()[0]
        found += json.loads(out[out.index("RESULT") + 6:].splitlines()[0])
    if "--details" in sys.argv:
        for r in sorted(found, key=lambda r: r["i"]):
            low, high = BANDS[r["kind"]]
            print(f"{'  ' if low <= r['score'] <= high else '! '}{r['kind']:<12}{r['score']:6.1f} {r['points']:<6}{r['question'][:60]}")
    print(f"{'':6}{'answer':<13}{'average':>8}{'lowest':>8}{'highest':>8}   in expected range")
    ok = 0
    for half in ("tune", "check"):
        for kind, (low, high) in BANDS.items():
            scores = [r["score"] for r in found if r["set"] == half and r["kind"] == kind]
            inside = sum(low <= s <= high for s in scores)
            ok += inside
            print(f"{half:<6}{kind:<13}{sum(scores) / len(scores):8.1f}{min(scores):8.1f}{max(scores):8.1f}   {inside}/{len(scores)} ({low}-{high})")
    print(f"In range overall: {ok}/{len(found)}")


if __name__ == "__main__":
    main()
