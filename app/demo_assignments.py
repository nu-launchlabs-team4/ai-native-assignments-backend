"""Demo courses built from real course assignments, for the showcase (backend #64).

Each assignment is written as a professor would send it (AssignmentFields), so the API's
own rules check the demo data. app/seed.py creates whatever is missing.
"""

from dataclasses import dataclass

from app.assignments.schemas import AssignmentFields

# The JSON parser interface the Program Design assignments provide, unchanged by students.
JSON_PARSER_INTERFACE = """package parser;

/**
 * A parser that reads Json one character at a time.
 *
 * @param <T> what output() returns once valid Json has been read
 */
public interface JsonParser<T> {
  /** Read the next character, and return this parser. */
  JsonParser<T> input(char c) throws InvalidJsonException;

  /** The result of the Json read so far. */
  T output();
}
"""

INVALID_JSON_EXCEPTION = """package parser;

/** Thrown by a JsonParser when the characters read so far can't be valid Json. */
public class InvalidJsonException extends Exception {
  public InvalidJsonException(String message) {
    super(message);
  }
}
"""

JSON_NODE = """package jsontree;

/** A node in the Json hierarchy. */
public abstract class JsonNode {
  /** This node as a well-formatted Json string, two spaces per level of nesting. */
  public abstract String prettyPrint();
}
"""

# The course's own tests for A3, which students run from the workspace (backend #56).
JSON_STRING_TEST = """package jsontree;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;

import org.junit.jupiter.api.Test;

/** The course's tests for JsonString. Add your own tests beside these. */
class JsonStringTest {
  @Test
  void prettyPrintQuotesTheValue() {
    assertEquals("\\"hello\\"", new JsonString("hello").prettyPrint());
  }

  @Test
  void equalStringsAreEqual() {
    assertEquals(new JsonString("a"), new JsonString("a"));
    assertEquals(new JsonString("a").hashCode(), new JsonString("a").hashCode());
  }

  @Test
  void differentStringsAreNotEqual() {
    assertNotEquals(new JsonString("a"), new JsonString("b"));
  }
}
"""

RUBRIC_SCHEDULES = [
    {"title": "Every conflicting pair listed", "description": "", "points": 6},
    {"title": "Classification justified", "description": "From the precedence graph", "points": 4},
]
RUBRIC_GRAPH = [
    {"title": "An arrow for every conflict", "description": "In the right direction", "points": 5},
    {"title": "Cycle identified correctly", "description": "", "points": 2},
]
RUBRIC_DESIGN = [
    {"title": "Correct against the specification", "description": "", "points": 40},
    {
        "title": "Clean design",
        "description": "No repeated code, sensible access modifiers",
        "points": 20,
    },
    {"title": "Tests", "description": "Strong enough to survive mutation testing", "points": 25},
    {"title": "Javadoc on every class and public method", "description": "", "points": 15},
]
RUBRIC_DEPLOY = [
    {
        "title": "App deployed and reachable",
        "description": "Landing page links to every lab",
        "points": 60,
    },
    {"title": "Repositories linked", "description": "", "points": 20},
    {"title": "Deployment problems explained", "description": "", "points": 20},
]


@dataclass(frozen=True)
class DemoAssignment:
    fields: AssignmentFields
    # The title of an earlier assignment in the same course that this one builds on.
    builds_on: str | None = None


@dataclass(frozen=True)
class DemoCourse:
    title: str
    assignments: tuple[DemoAssignment, ...]


DATABASES = DemoCourse(
    "Databases (Demo)",
    (
        DemoAssignment(
            AssignmentFields.model_validate(
                {
                    "title": "HW 10: Concurrency control",
                    "instructions": (
                        "Three transactions run concurrently. Schedule S1 is:\n\n"
                        "R1(A) W2(A) R2(B) W3(B) R3(C) W1(C)\n\n"
                        "Answer each question from your own analysis before asking the tutor."
                    ),
                    "help_level": "approach",
                    "questions": [
                        {
                            "prompt": (
                                "List every conflicting pair of operations in S1. "
                                "Is S1 conflict-serializable? Justify it."
                            ),
                            "answer_type": "text",
                            "rubric": RUBRIC_SCHEDULES,
                        },
                        {
                            "prompt": "Draw the precedence graph for S1.",
                            "answer_type": "graph",
                            "rubric": RUBRIC_GRAPH,
                        },
                        {
                            "prompt": (
                                "T1 holds a lock on A and waits for B. T2 holds B and waits "
                                "for C. T3 holds C and waits for A. Draw the waits-for graph. "
                                "Is there a deadlock?"
                            ),
                            "answer_type": "graph",
                        },
                        {
                            "prompt": (
                                "Describe the wound-wait protocol and say what it does to the "
                                "three transactions above, given T1 is the oldest."
                            ),
                            "answer_type": "text",
                        },
                        {
                            "prompt": "Upload your complete write-up as a PDF, or photos of it.",
                            "answer_type": "file",
                        },
                    ],
                }
            )
        ),
    ),
)

PROGRAM_DESIGN = DemoCourse(
    "Program Design (Demo)",
    (
        DemoAssignment(
            AssignmentFields.model_validate(
                {
                    "title": "A2: JSON parser",
                    "instructions": (
                        "Write a Json validator that reads one character at a time and "
                        "implements the provided JsonParser interface."
                    ),
                    "test_runs_enabled": True,
                    "questions": [
                        {
                            "prompt": "Implement JsonValidator in the parser package.",
                            "answer_type": "code_project",
                            "language": "java",
                            "starter_files": [
                                {
                                    "path": "parser/JsonParser.java",
                                    "content": JSON_PARSER_INTERFACE,
                                    "read_only": True,
                                },
                                {
                                    "path": "parser/InvalidJsonException.java",
                                    "content": INVALID_JSON_EXCEPTION,
                                    "read_only": True,
                                },
                                {
                                    "path": "parser/JsonValidator.java",
                                    "content": "package parser;\n",
                                },
                            ],
                        },
                        {
                            "prompt": "Explain the states your validator moves through.",
                            "answer_type": "text",
                        },
                    ],
                }
            )
        ),
        DemoAssignment(
            AssignmentFields.model_validate(
                {
                    "title": "A3: JSON tree",
                    "instructions": (
                        "Add to the Json code you developed in A2: a hierarchy of nodes that "
                        "can be built programmatically, pretty-printed and compared, and a "
                        "parser that returns the tree. Only JDK classes; no new public methods."
                    ),
                    "rubric_points_visible": True,
                    "test_runs_enabled": True,
                    "questions": [
                        {
                            "prompt": (
                                "Implement JsonString, IJsonArray, JsonArray, IJsonObject, "
                                "JsonObject and JsonTreeBuilder in the jsontree package, with "
                                "prettyPrint() and equals(), and their tests."
                            ),
                            "answer_type": "code_project",
                            "language": "java",
                            "starter_files": [
                                {
                                    "path": "parser/JsonParser.java",
                                    "content": JSON_PARSER_INTERFACE,
                                    "read_only": True,
                                },
                                {
                                    "path": "parser/InvalidJsonException.java",
                                    "content": INVALID_JSON_EXCEPTION,
                                    "read_only": True,
                                },
                                {
                                    "path": "jsontree/JsonNode.java",
                                    "content": JSON_NODE,
                                    "read_only": True,
                                },
                                {
                                    "path": "test/jsontree/JsonStringTest.java",
                                    "content": JSON_STRING_TEST,
                                    "read_only": True,
                                },
                            ],
                            "rubric": RUBRIC_DESIGN,
                        },
                        {
                            "prompt": (
                                "Why should two Json arrays compare as sequences but two Json "
                                "objects as sets? Point to where your equals() does each."
                            ),
                            "answer_type": "text",
                        },
                    ],
                }
            ),
            builds_on="A2: JSON parser",
        ),
    ),
)

WEB_DEVELOPMENT = DemoCourse(
    "Web Development (Demo)",
    (
        DemoAssignment(
            AssignmentFields.model_validate(
                {
                    "title": "A3: Kambaz on Vercel",
                    "instructions": (
                        "Complete the Chapter 3 lab and Kambaz exercises and deploy them to "
                        "Vercel. The landing page lists your name and section, links to each "
                        "lab, to Kambaz and to your repositories."
                    ),
                    "questions": [
                        {
                            "prompt": "Submit your deployed landing page and your repositories.",
                            "answer_type": "link",
                            "link_labels": [
                                "Landing page on Vercel",
                                "Frontend repository",
                                "Backend repository",
                            ],
                            "rubric": RUBRIC_DEPLOY,
                        },
                        {
                            "prompt": (
                                "What broke when you deployed to Vercel, and how did you find "
                                "and fix it?"
                            ),
                            "answer_type": "text",
                        },
                    ],
                }
            )
        ),
    ),
)

DEMO_COURSES = (DATABASES, PROGRAM_DESIGN, WEB_DEVELOPMENT)
