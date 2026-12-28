"""
Checks the content scores against answers of known quality.

20 questions from the question bank, each with a plain-words answer (correct,
but not in the model answer's wording), a short correct answer, a partial answer and a wrong answer,
written the way speech recognition returns them (no punctuation). Off-topic
answers are other questions' plain answers. The answers were written for this
check by the developers, so the figures show whether the scoring behaves
sensibly; they are not a study with human raters (see evaluate_accuracy.py).

"tune" questions may be used to choose thresholds. "check" questions are held
back and only used to confirm the result.

    TESTING=1 MONGO_TARGET=local python scoring_benchmark.py [--details]
"""
import json
import os
import subprocess
import sys

PARTS = 4  # run side by side: about 40 seconds instead of over two minutes

# question text -> (plain-words correct answer, partial answer, wrong answer)
ANSWERS = {
    "What is a neural network, in simple terms?": (
        "it is a computer model that is loosely based on how the brain works there are many small units joined together in layers and each link has a number that says how important it is while it practices on examples it keeps changing those numbers until its guesses are close to the right answer",
        "it is something that works a bit like our brain and it learns from examples",
        "a neural network is the cable and router setup that connects computers in an office so they can share files"),
    "What is accuracy as a model metric, and when can it be misleading?": (
        "it tells you how many predictions the model got right out of all of them but if almost all your examples belong to one class then the model can just guess that class every time and look great while being useless so you should look at precision and recall too",
        "accuracy is how many answers the model got right as a percentage",
        "accuracy is how fast the model gives a prediction and it is misleading when the computer is slow"),
    "What is the difference between classification and regression?": (
        "in classification you put things into groups like deciding if an email is spam or not and in regression you guess a number like how much a house will cost and in both cases you train on examples that already have answers",
        "classification is when you put things into groups like spam or not spam",
        "regression puts things into groups and classification predicts a number like a price"),
    "What is the difference between HTML, CSS and JavaScript in a web page?": (
        "html is like the skeleton with the text and pictures css is the clothes so the colors and fonts and where things sit and javascript is what makes it do things when you press a button or load new information",
        "html is the structure of the page and css makes it look nice",
        "html is used for the database css sends emails and javascript is the server that stores the files"),
    "What is the difference between the GET and POST HTTP methods?": (
        "you use get when you only want to read something from the server and whatever you send shows up in the link and you use post when you are submitting something like a sign up form so it gets saved and that information travels inside the request not in the link",
        "get is for getting data from the server and post is for sending",
        "get deletes the data on the server and post is used to restart it"),
    "What is a foreign key, and why is it used?": (
        "it is a field in a table that points to the id of a row in a different table like an order storing which customer made it so the two tables are linked and you cannot save an order for a customer who is not there",
        "it connects two tables together",
        "a foreign key is a password that people from other countries use to open the database"),
    "What does the SQL SELECT statement do, and what is the WHERE clause used for?": (
        "select is how you get data out of a table and you say which columns you want and where lets you keep only the rows you care about like only people who live in lahore",
        "select is used to get data from a table",
        "select removes a table and where tells the computer which folder the database is saved in"),
    "Why is hand hygiene so important in a hospital?": (
        "because germs mostly travel on our hands from one person to another so if you wash or use sanitizer before and after you touch each patient fewer people catch infections and you stay safe yourself too",
        "because hands have germs and you can make people sick",
        "it is important because clean hands look professional and make the uniform last longer"),
    "What would you do if a patient refused to take their prescribed medicine?": (
        "i would stay calm and ask them why maybe they are scared or it made them feel sick before then i would explain in easy language what it does but i would not force them it is their choice and i would let the doctor know and write it down in the file",
        "i would ask them why they do not want it and tell the doctor",
        "i would hold them down and make them swallow it or hide it in their food without telling anyone"),
    "How do you keep students engaged during a lesson?": (
        "i begin with something fun or surprising and i do not talk for too long i let them work in groups and discuss and i connect it to their daily life and i ask them questions and tell them well done when they try",
        "i ask them questions so they do not get bored",
        "i read the whole textbook aloud for an hour and tell everyone to stay silent and copy it"),
    "What would you do if many students still did not understand a topic after your explanation?": (
        "i would not get angry i would ask them which part is confusing then teach it again in another way maybe with a drawing or an easier example or something they can do with their hands and then check if they got it before i go to the next topic",
        "i would explain it again to them",
        "i would move on to the next chapter because the syllabus has to finish and give them a low grade"),
    "What are the three main financial statements?": (
        "there is one that shows how much you earned and spent and what profit was left then there is one that shows what the company owns and what it owes on a certain day and the last one shows the actual cash coming in and going out",
        "the income statement which shows profit and the balance sheet",
        "the three statements are the bank statement the salary slip and the electricity bill"),
    "What is depreciation, and why do companies record it?": (
        "when a company buys something big like a machine it loses value every year so instead of counting the full price in one year they spread it over the years they use it that way the cost matches the income the machine helps to make",
        "it means that a machine loses value over time",
        "depreciation is when the company earns more money each year because the price of its products goes up"),
    "What is a contract, and what makes it valid?": (
        "it is an agreement that the law will enforce one side offers something the other side accepts both give something in return they both mean it to be legal and they must be old enough and able to agree",
        "it is an agreement between two people that they sign",
        "a contract is a court punishment and it is valid when the police approve it"),
    "What is market segmentation?": (
        "it is when you split all your possible buyers into smaller groups who are alike for example by age or how much they earn or where they live or their lifestyle and then you make ads and products that fit each group",
        "it is dividing customers into groups",
        "market segmentation is when you close some shops because the market is losing money"),
    "What would you do if two employees in a team kept arguing with each other?": (
        "i would first talk to each of them alone to hear what happened then sit down with both of them in private and not take sides we would talk about the work problem and find something they both agree to and after a week or two i would check if it is better",
        "i would talk to them and ask them to stop",
        "i would fire the one who joined last and tell the whole office about their fight"),
    "What is the difference between a vector image and a raster image?": (
        "raster is made of tiny dots like a photo from your phone so if you make it bigger it gets blurry but vector uses math shapes and lines so you can make it as big as you want and it stays sharp that is why companies want their logo like that",
        "a raster image gets blurry when you make it bigger",
        "a vector image is black and white and a raster image has colors"),
    "Why is concrete reinforced with steel bars?": (
        "concrete can take a lot of weight pushing down on it but if you pull or bend it it cracks steel is very good when it is pulled so when you put them together the beam can bend a little and hold the load without breaking",
        "to make it stronger so it does not crack",
        "the steel bars are there to make the concrete lighter and to give it a nice color"),
    "What is a SWOT analysis?": (
        "you make four lists for a business what it is good at and bad at on the inside and then chances it could use and dangers from outside and that helps you choose what to do next",
        "it is about the strengths and weaknesses of a company",
        "it is a test that checks if the computers of the company have a virus"),
    "What is the difference between a lead and a prospect?": (
        "a lead is just someone who showed a bit of interest like they filled your form but you do not know much about them yet and a prospect is someone you already checked and they really need it and have the money and can decide to buy so you spend your time on them",
        "a lead is a person who might be interested in the product",
        "a lead is a customer who already paid and a prospect is one who asked for a refund"),
}
# Short correct answers (about 10 seconds of speech), several with words the
# speech recognition typically gets wrong. This is how most real answers look.
SHORT = {
    "What is a neural network, in simple terms?": "a new role network is lots of tiny math units connected together that learn by guessing and then fixing their mistakes again and again",
    "What is accuracy as a model metric, and when can it be misleading?": "accuracy is the percentage of predictions the model gets right and it is misleading when one class is much bigger than the other called in balance data",
    "What is the difference between classification and regression?": "classification tells you which category something is in and regression gives you a number like tomorrow's temperature",
    "What is the difference between HTML, CSS and JavaScript in a web page?": "html is the content of the page css is the styling and java script makes it interactive like when you click a button",
    "What is the difference between the GET and POST HTTP methods?": "get only reads data and you can see the values in the url post sends data in the body to create something new",
    "What is a foreign key, and why is it used?": "a foreign key is a column that points to the primary key of another table so that the tables are connected and the data stays correct",
    "What does the SQL SELECT statement do, and what is the WHERE clause used for?": "select shows the columns you want from a table and where filters the rose by some condition",
    "Why is hand hygiene so important in a hospital?": "clean hands stop germs from spreading from one patient to another so there are less infections",
    "What would you do if a patient refused to take their prescribed medicine?": "first i would ask why they are refusing and explain why it is important if they still say no i respect it and inform the doctor",
    "How do you keep students engaged during a lesson?": "i use group activities and real life examples and i keep asking questions so everyone takes part",
    "What would you do if many students still did not understand a topic after your explanation?": "i would find out what part they did not get and explain it in a different way with simple examples then ask questions to check",
    "What are the three main financial statements?": "the income statement the balance sheet and the cash flow statement they show profit what the company owns and how the cash moves",
    "What is depreciation, and why do companies record it?": "it is spreading the cost of an asset over the years it is used because the machine becomes older and loses its value",
    "What is a contract, and what makes it valid?": "a contract is a legal agreement and it needs an offer an acceptance and something of value from both sides",
    "What is market segmentation?": "it means breaking the market into groups by age location or habits so the company can target the right people",
    "What would you do if two employees in a team kept arguing with each other?": "i would listen to both of them separately find the real reason and then help them agree on a solution together",
    "What is the difference between a vector image and a raster image?": "raster images are made of pixels and get blurry when you zoom vector images are made with math so they stay sharp at any size",
    "Why is concrete reinforced with steel bars?": "concrete is weak when it is stretched and steel is strong in tension so together they do not crack under the load",
    "What is a SWOT analysis?": "it means strengths weaknesses opportunities and threats and a company uses it to plan its strategy",
    "What is the difference between a lead and a prospect?": "a lead is anyone who shows interest and a prospect is a lead you have checked who has the budget and really needs the product",
}
VAGUE = "that is a very good question i think it is really important and it depends on the situation and there are many things to say about it and i have a lot of experience with it"

# What a sensible score looks like for each kind of answer.
BANDS = {"model": (85, 100), "plain": (60, 100), "short": (55, 100), "partial": (20, 65), "wrong": (0, 45), "off_topic": (0, 20), "vague": (0, 20)}


def rows(part):
    from database import questions_collection
    from services.nlp_analyzer import analyze_transcript
    texts = list(ANSWERS)
    for i, text in enumerate(texts):
        if i % PARTS != part:
            continue
        q = questions_collection.find_one({"question_text": text})
        if not q:
            raise SystemExit(f"Question not in the bank: {text}")
        plain, partial, wrong = ANSWERS[text]
        cases = {"model": q["expected_answer"], "plain": plain, "short": SHORT[text], "partial": partial, "wrong": wrong,
                 # the neighbouring question (often the same field) and a far one
                 "off_topic": ANSWERS[texts[(i + 1) % len(texts)]][0],
                 "off_topic ": ANSWERS[texts[(i + 9) % len(texts)]][0], "vague": VAGUE}
        for kind, answer in cases.items():
            r = analyze_transcript(question_text=text, expected_answer=q["expected_answer"], tags=q.get("tags"),
                                   difficulty=q.get("difficulty") or "Medium", transcript=answer)
            yield ("tune" if i % 2 == 0 else "check"), text, kind.strip(), r["content_score"]


def main():
    if "--part" in sys.argv:
        print("RESULT" + json.dumps(list(rows(int(sys.argv[-1])))))
        return
    runs = [subprocess.Popen([sys.executable, os.path.abspath(__file__), "--part", str(n)],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) for n in range(PARTS)]
    outputs = [run.communicate()[0] for run in runs]
    data = [tuple(row) for out in outputs for row in json.loads(out.split("RESULT", 1)[1])]
    if "--details" in sys.argv:
        for split, text, kind, score in data:
            print(f"{split:5} {kind:9} {score:5.1f}  {text[:60]}")
    ok_all = 0
    print(f"{'':6}{'answer':10}{'average':>8}{'lowest':>8}{'highest':>8}   in expected range")
    for split in ("tune", "check"):
        for kind, (lo, hi) in BANDS.items():
            s = [score for sp, _, k, score in data if sp == split and k == kind]
            ok = sum(lo <= v <= hi for v in s)
            ok_all += ok
            print(f"{split:6}{kind:10}{sum(s)/len(s):8.1f}{min(s):8.1f}{max(s):8.1f}   {ok}/{len(s)} ({lo}-{hi})")
    print(f"In range overall: {ok_all}/{len(data)}")
    return ok_all / len(data)


if __name__ == "__main__":
    main()
