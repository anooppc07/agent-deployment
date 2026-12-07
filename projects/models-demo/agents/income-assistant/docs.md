Estimates the chance that a person's yearly income is over 50K. The agent's own model (gpt-5.4-nano) turns the
question into a row of census features and calls the team's classic ML model **income-clf-v2** (an Azure Machine
Learning endpoint) as a tool, through the AI gateway: the platform's kill switch, call limits and identity apply to
every call. A statistical estimate from 1994 census data, for demonstration; not for decisions about people.
