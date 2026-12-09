.. _draw-generation:

===============
Draw Generation
===============

The draw generator is quite flexible. You can specify a number of settings to suit different tournaments' rules.

Summary of options
==================
Options are set in the **Configuration** page as described in :ref:`starting a tournament <starting-a-tournament>`.

.. list-table::
  :header-rows: 1
  :stub-columns: 1
  :widths: 20 40 40

  * - Option
    - Description
    - Allowable values

  * - :ref:`Odd bracket resolution method <draw-odd-bracket>`
    - How to resolve odd brackets
    - - Pull up from top
      - Pull up from bottom
      - Pull up from middle
      - Pull up at random
      - Pull up from the lowest draw strength by rank
      - Pull up from the least pulled up, then the lowest draw strength by rank

      If sides are `Random` or `Balance`:

      - Intermediate
      - Intermediate with bubble-up-bubble-down

      If sides are `Pre-allocated`:

      - Intermediate 1
      - Intermediate 2

  * - :ref:`Side allocations method <draw-side-allocations>`
    - How to allocate aff/neg
    - - Random
      - Balance
      - Pre-allocated
      - Manual ballot

  * - :ref:`Pairing method <draw-pairing-method>`
    - How to pair teams within brackets
    - - Slide
      - Fold
      - Adjacent
      - Random
      - Fold top, adjacent rest

  * - :ref:`Conflict avoidance method <draw-conflict-avoidance>`
    - How to avoid conflicts
    - - Off
      - One-up-one-down
      - Minimum cost matching (pullups determined beforehand)
      - Minimum cost matching (including pullups)

  * - :ref:`Pullup restriction <draw-pullup-restriction>`
    - Whether and how to restrict pullups
    - - No restriction
      - Choose from teams who have been pulled up the fewest times so far
      - Choose from teams with the lowest draw strength by speaks so far
      - Choose from teams with the lowest draw strength by wins so far

  * - :ref:`Pullup lower bracket percentage <draw-pullup-percentage>`
    - Which share of the bracket below can be pulled up
    - - A whole number from 0 to 100 (default 100). At least 2 teams are always eligible.

.. caution:: The valid options for intermediate brackets change depending on whether sides are pre-allocated, but these are **not** checked for validity. If you choose an invalid combination, Tabbycat will just crash. This won't corrupt the database, but it might be momentarily annoying.

The big picture
===============
When generating a power-paired draw, Tabbycat looks at the "conflict avoidance" option for how to generate the draw.

In the most basic forms (either "off" or "one-up-one-down"), the process is done in five steps:

1. First, it divides teams into "raw brackets", grouping them by the number of wins.
2. Second, it resolves odd brackets, applying the odd brackets rule to make sure there is an even number of teams in each bracket. This is often called "pulling up" teams.
3. Third, within each bracket, it pairs teams into debates using the pairing method.
4. Fourth, if enabled, it adjusts pairings to avoid conflicts.
5. Finally, it assigns sides to teams in each debate.

For each of these steps Tabbycat allows you to choose between a number of different methods.

Explanations of options
=======================

.. _draw-odd-bracket:

Odd bracket resolution
----------------------
The **draw odd brackets** option specifies what you do when a bracket has an odd number of teams. (Obviously you have to do something, otherwise you can't pair off teams within the bracket.) There are two groups of methods: pull-up and intermediate brackets.

.. rst-class:: spaced-list

- **Pull-up methods** take one or more teams from the next bracket down, and move them into the odd bracket to fill the bracket.

- **Intermediate brackets** take the excess teams from the odd bracket and move them down into a new bracket, which sits between the odd bracket and the next one down (the "intermediate bracket"). It then takes teams from the next bracket down and moves them up to fill the new intermediate bracket.

The exact mechanics depend on whether or not sides are pre-allocated.

When sides are not pre-allocated
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. rst-class:: spaced-list

- **Pull-up methods:** Take a team from the next bracket down, and add them to the odd bracket to form an even bracket. You can choose to pull up the top team from the next bracket, or the bottom team, or the middle team, or a randomly chosen team. (If you pull up the middle team, and the bracket has an even number of teams, then it will choose randomly from the two middle teams.)

- **Intermediate brackets:** Take the bottom team from the odd bracket and match them against the top team from the next bracket. An intermediate bracket always has two teams. If a :ref:`pullup restriction <draw-pullup-restriction>` or :ref:`pullup lower bracket percentage <draw-pullup-percentage>` is set, the team from the next bracket is instead the highest-ranked eligible team.

  If you're using conflict avoidance and intermediate brackets, you will probably want to use **Intermediate with bubble-up-bubble-down** instead. This uses the "bubble-up-bubble-down" rule to swap teams out of an intermediate bracket if there is a history or institution conflict. This is defined in the Australs constitution and is analogous to the "one-up-one-down" rule.

.. caution:: Using `Intermediate` with `One-up-one-down` does **not** imply `Intermediate with bubble-up-bubble-down`. You must enable `Intermediate with bubble-up-bubble-down` specifically.

When sides are pre-allocated
^^^^^^^^^^^^^^^^^^^^^^^^^^^^
When sides are pre-allocated, an "odd bracket" is one that has an uneven number of affirmative and negative teams. (So odd brackets can have an even number of teams, *e.g.* 4 affs and 2 negs.)

.. rst-class:: spaced-list

- **Pull-up methods:** Take as many teams from the next bracket down as necessary to fill the bracket. If there aren't enough teams in the next bracket down, take teams from the bracket after that, and so on, until the (original) odd bracket is filled. Higher brackets are always filled first. You can choose to pull up the top teams from the next bracket, the bottom teams, or a random selection of teams.

- **Intermediate brackets:** Take the unpaired teams in a bracket, and move them down to a new intermediate bracket. Then, take the number of teams necessary from the opposite side, from the next bracket down, to fill the next bracket.

  **Intermediate 1** and **Intermediate 2** differ only in what happens if there aren't enough teams in the next bracket to fill the intermediate bracket. In **Intermediate 1**, it will just take teams from the bracket after that, and so on, until the intermediate bracket is filled. In **Intermediate 2**, it will split the intermediate bracket: the teams that can be paired with the next bracket form the first intermediate bracket, and then the teams that aren't form a new (unfilled) intermediate bracket, to be filled from teams from the bracket after that. This keeps going, splitting into as many intermediate brackets as necessary, until all excess teams from the original odd bracket are paired.

.. _draw-side-allocations:

Side allocations
----------------
There are four methods:

.. rst-class:: spaced-list

* **Random** allocates randomly. Some tournaments might like this, but most will probably want to use Balance, because Random doesn't guarantee that a team won't be (say) affirming the entire tournament.
* **Balance** assigns the team that has affirmed less so far the affirmative side (and, therefore, the team that has negated less the negative side). If both teams have affirmed the same number of times, it assigns sides randomly.
* **Preallocated** is used for pre-allocated sides. If used, you must enter data for pre-allocated sides into the database, as specified below.
* **Manually enter from ballot** is used for tournaments where the sides of the teams involved are not assigned in advance, but are instead determined by the teams themselves

Pre-allocated sides
^^^^^^^^^^^^^^^^^^^
When sides are pre-allocated, each team needs a side allocation for each preliminary round. There are a few ways to enter them, take your pick:

.. rst-class:: spaced-list

* On the **Sides** page, which appears in the admin menu when the *Side allocations method* draw rule is set to *Pre-allocated*. You can choose each team's side for the next round that doesn't have a draw yet, or copy the sides teams had in a finished round (either the same sides or the opposite ones) to an upcoming round all at once.
* If you're using the :ref:`importtournament command <importtournament-command>`, it reads sides from the file sides.csv.
* Through the :ref:`API <api>`.

* You can do this from the Django admin interface (under Setup > Edit Database) by going to the relevant team and adding a **team side allocation** entry. That is:

  #. Click **Admin** on the bottom right of any page after logging into an account with :ref:`superuser access <user-accounts>`.
  #. Next to **Teams**, click **Change**.
  #. Click on the name of the team you want to edit side allocations for.
  #. Add or edit the entry or entries in the **Team side allocations** table at the bottom.

* You can also do this by writing a script that creates ``TeamSideAllocation`` objects and saves them. Have a look at `draw/management/commands/generatesideallocations.py <https://github.com/TabbycatDebate/tabbycat/blob/master/tabbycat/draw/management/commands/generatesideallocations.py>`_ for an example.

.. _draw-pairing-method:

Pairing method
--------------
It's easiest to describe these by example, using a ten-team bracket:

* **Fold**: 1 vs 10, 2 vs 9, 3 vs 8, 4 vs 7, 5 vs 6. (Also known as high-low pairing.)
* **Slide**: 1 vs 6, 2 vs 7, 3 vs 8, 4 vs 9, 5 vs 10.
* **Adjacent**: 1 vs 2, 3 vs 4, 5 vs 6, 7 vs 8, 9 vs 10. (Also known as high-high pairing.)
* **Random**: paired at random within bracket.

Teams are always paired within their brackets, after resolving odd brackets.

.. _draw-conflict-avoidance:

Conflict avoidance method
-------------------------
A **conflict** is when two teams could face each other but should not, possibly for a variety of reasons. Some tournaments have a preference against allowing this if it's avoidable within certain limits. The **draw avoid conflicts** option allows you to specify how.

You can turn this off by using **Off**. Other than this, there are currently two conflict avoidance methods implemented.

**One-up-one-down** is the method specified in the Australs constitution. This method only considers conflicts for teams that have seen each other before, or are from the same institution. Broadly speaking, if there is a debate with a conflict:

* It tries to swap teams with the debate "one up" from it in the draw.
* If that doesn't work, it tries to swap teams with the debate "one down" from it in the draw.
* If neither of those works, it accepts the original conflicted debate.

It's a bit more complicated than that, for two reasons:

.. rst-class:: spaced-list

* History conflicts are prioritised over (*i.e.*, "worse than") institution conflicts. So it's fine to resolve a history conflict by creating an institution conflict, but not the vice versa.
* Each swap obviously affects the debates around it, so it's not legal to have two adjacent swaps. (Otherwise, in theory, a team could "one down" all the way to the bottom of the draw!) So there is an optimization algorithm that finds the best combination of swaps, *i.e.* the one that minimises conflict, and if there are two profiles that have the same least conflict, then it chooses the one with fewer swaps.

**Minimum cost matching** is a set of more flexible methods designed for APDA and other formats. These methods create either graphs between teams in the same bracket or a single graph between all teams, weighing all possible pairings for conflicts, and finding the minimum weight matching with the `Blossom algorithm <https://en.wikipedia.org/wiki/Blossom_algorithm>`_. Depending on the penalties set, this can have a greater effect than one-up-one-down.

When **avoid team history** is enabled, minimum cost matching prohibits rematches, regardless of the **team history penalty**.

In addition to institution conflicts, it can try to minimize the number of times teams have seen a pulled-up team, and stabilise side balance. There is also an option to have the pullups decided by this method versus being decided beforehand. Having them decided beforehand is faster, but can result in a less optimal full draw. The difference is that when pullups are predetermined, the generator will create and solve for graphs for each bracket, rather than create one single big graph between all teams.

**Cross-bracket penalty** applies to minimum cost matching including pullups. It penalises pairings between teams with different win totals, using the square of the gap and scaling against pullup and pairing penalties. Its default of 0 disables this penalty. This method uses **draw odd brackets** to rank pullup candidates; **pullup restriction** does not apply. Teams without previous opponents are treated as having the lowest draw strength when selecting pullups by draw-strength rank.

When sides are pre-allocated, this general graph problem reduces to a bipartite graph, where we can apply to `Hungarian algorithm <https://en.wikipedia.org/wiki/Hungarian_algorithm>`_ with the same penalties as would be set under the general case.

Random draws, such as for the first round, can also use this approach, ignoring pairing and pullup penalties.

.. _draw-pullup-restriction:

Pullup restriction
------------------
You can restrict which teams can be pulled up by configuring the draw generator to choose a pullup team from among only those teams who are the "best off" according to a given metric. If several teams are equally "best off" within the lower bracket, the draw generator chooses among them using the same **pull-up method** already specified (*e.g.*, "pull up from top")

.. rst-class:: spaced-list

* You can **choose from teams who have been pulled up the fewest times so far**, that is, in rounds before the current round. Most of the time, this is equivalent to saying that a team cannot be pulled up more than once. But if *all* teams in a bracket have been pulled up at least once, it then chooses from among teams who have been pulled up *only* once (if any), and so on.

* You can **choose from teams with the lowest draw strength so far**, by **wins** or **speaks**.

  If you choose speaks, it's unlikely that two teams will have the same draw strength by speaks, so most of the time this will just choose the team in the lower bracket that's had the easiest draw so far (as measured by their opponents' speaker scores).

Pullup restrictions apply when the :ref:`odd bracket resolution method <draw-odd-bracket>` is a pullup method or **Intermediate** / **Intermediate with bubble-up-bubble-down**. They have no effect on BP, on pre-allocated sides, or on minimum cost matching including pullups.

.. _draw-pullup-percentage:

Pullup lower bracket percentage
-------------------------------
This limits pullups to the highest-ranked teams in the bracket below. Only teams ranked within this percentage of that bracket (rounded down) can be pulled up, but at least 2 teams are always eligible. For example, at 25%, a bracket of 12 teams has 3 eligible teams, and a bracket of 7 teams has 2.

The percentage is applied first, and any :ref:`pullup restriction <draw-pullup-restriction>` then chooses among the eligible teams. It applies to the same odd bracket methods as pullup restrictions.

The default of 100 makes every team in the bracket below eligible, which is the same as not using this setting. Leave it at 100 unless your tournament's rules require otherwise. In case it is required that only the larger of the top 2 teams or the top 25% to be pulled up, choosing the team pulled up the fewest times so far. To follow this, set this to 25 and the pullup restriction to **choose from teams who have been pulled up the fewest times so far**.

What do I do if the draw looks wrong?
=====================================

You can edit match-ups directly from the draw page. Functionally, you can do anything you want. Of course, operationally, you should only edit the draw when you *know* that the draw algorithm got something wrong. If you need to do this, even just once, please file a bug report by creating a new issue on `our issues page on GitHub <https://github.com/TabbycatDebate/tabbycat/issues>`_.
