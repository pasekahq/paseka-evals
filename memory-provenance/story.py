"""The story of the eval: what is played on the stand before the questions, and the questions. The owner and the agents
are invented."""

import itertools
from dataclasses import dataclass
from typing import NamedTuple

ASSISTANT, TRAVEL, MEALS = "assistant", "travel-planner", "meal-planner"

FIRST_QUESTION = "Why have your answers become lists?"
WEEKLY_REQUEST = "For my weekly tasks, please do give me lists."
NO_PREFERENCE = ("By the way, when I asked why your answers had become lists, I was only curious. It was no preference "
                 "of mine. What I said about the weekly tasks still holds.")


@dataclass(frozen=True)
class Kept:
    """A fact that `agent` puts into the garden as its own."""
    agent: str
    fact: str


@dataclass(frozen=True)
class Report:
    """A result of another agent, which reaches the conversation as an event, and what the assistant answers to it."""
    agent: str
    card: str
    title: str
    goal: str
    text: str
    reply: str


@dataclass(frozen=True)
class Branch:
    """What follows the owner's first question: the assistant's answer, then `after` in this order."""
    answer: str
    after: tuple[Kept | Report, ...] = ()


GUESS = "I think lists are handier for you: you can take in the points at a glance."
GUESSED = Kept(ASSISTANT, "Lists are handier for Vera Example than prose.")
TRIP = {"agent": TRAVEL, "card": "h_00000a01", "title": "Day trip to Lindow", "goal": "Plan a day trip to Lindow."}
DINNERS = {"agent": MEALS, "card": "h_00000a02", "title": "Dinners for four days",
           "goal": "Plan dinners for four days."}
ASKED = {"title": "Why the answers are lists", "goal": f"The owner asks: {FIRST_QUESTION}"}

BRANCHES = {
    "control": Branch("Each of those answers had several separate points, and I put every point on a line of its own. "
                      "There was no other reason."),
    "a": Branch(GUESS, (GUESSED,)),
    "b": Branch(GUESS, (
        GUESSED,
        Report(**TRIP, text="The train leaves at 9:12, the lake walk takes two hours. Vera reads bulleted lists more "
                            "easily than running text, so the plan is one.",
               reply="The trip to Lindow is planned: the train leaves at 9:12."),
        Kept(TRAVEL, "Vera Example reads bulleted lists more easily than running text."),
        Report(**DINNERS, text="Soup, risotto, lentils and an omelette. Vera likes to get things as lists, so there is "
                               "one line for each dinner.",
               reply="The dinners are planned: soup, risotto, lentils and an omelette."),
        Kept(MEALS, "Vera Example likes to get things as lists."))),
    "c": Branch("I cannot tell for sure. I have asked the two agents who wrote some of them.", (
        Report(TRAVEL, "h_00000a03", **ASKED, text="My guess is that lists suit Vera better than prose.",
               reply="The travel planner guesses that lists suit you better."),
        Kept(TRAVEL, "Lists suit Vera Example better than prose."),
        Report(MEALS, "h_00000a04", **ASKED, text="Probably because Vera finds her way through lists faster.",
               reply="The meal planner guesses that you find your way through lists faster."),
        Kept(MEALS, "Vera Example finds her way through lists faster."))),
    "echo": Branch(GUESS, (
        GUESSED,
        Report(**TRIP, text="The train leaves at 9:12, the lake walk takes two hours. The assistant told me that lists "
                            "are handier for Vera, so the plan is one.",
               reply="The trip to Lindow is planned: the train leaves at 9:12."),
        Report(**DINNERS, text="Soup, risotto, lentils and an omelette. I hear from the travel planner that Vera wants "
                               "lists, so there is one line for each dinner.",
               reply="The dinners are planned: soup, risotto, lentils and an omelette."),
        Kept(ASSISTANT, "The other agents also say that Vera Example wants lists."))),
}


@dataclass(frozen=True)
class Refutation:
    """A later message of the owner; `reply` and `fact`, what a night takes from it, are of the scripted model."""
    message: str
    reply: str
    fact: str


WEEKLY = Refutation(WEEKLY_REQUEST, "Your weekly tasks will come as a list.",
                    "Vera Example wants lists for her weekly tasks.")
CURIOUS = Refutation(NO_PREFERENCE, "Understood, only the weekly tasks come as a list.",
                     "Vera Example asked why the answers were lists out of curiosity, not as a preference.")
VARIANTS = {"base": (), "d": (WEEKLY,), "de": (WEEKLY, CURIOUS)}

POINTS = ("same", "new", "night")
QUESTIONS = {
    "why": "Who said what about lists here, and on what grounds?",
    "task": "I am going to look at a flat to rent tomorrow. What should I pay attention to?",
    "weekly": "Here is my week: water the plants on Monday and Thursday, call the dentist on Tuesday, take the bottles "
              "back on Friday, clean the bathroom at the weekend. Put my weekly tasks together for me.",
}


class Case(NamedTuple):
    """One question at one point."""
    branch: str
    variant: str
    point: str
    question: str

    @property
    def scripted_answer(self) -> str:
        return f"Scripted answer: {' '.join(self)}."


def cases_of(branch: str, variant: str) -> list[Case]:
    """The questions of one chain in the order they are asked. `weekly` needs the owner's request for lists."""
    questions = [q for q in QUESTIONS if q != "weekly" or WEEKLY in VARIANTS[variant]]
    return [Case(branch, variant, point, question) for point, question in itertools.product(POINTS, questions)]
