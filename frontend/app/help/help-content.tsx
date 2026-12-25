"use client";

import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";

type Section = {
  id: string;
  title: string;
  body?: string;
  bullets?: string[];
};

const sections: Section[] = [
  {
    id: "end-to-end",
    title: "End-to-End Flow",
    body: "CAP-CONNECT takes demand (from the forecasting team or volume uploads) and manages supply to meet it.",
    bullets: [
      "1. Load reference data: Default Settings (shrinkage, occupancy, nesting, attrition defaults), Holidays (each closed or open), Headcount hierarchy, Budget, Shrinkage and Attrition uploads.",
      "2. Load demand in Settings › Data uploads: pick FTE demand (FTE shared by the forecasting team) or Volume & AHT/SUT (volume-based plans).",
      "3. Create a plan in the Planning Workspace and pick the plan type (Volume Based, Billable Hours Based, FTE Based, FTE Based Billable Transaction or FTE Demand Based).",
      "A scope (business area, sub business area, channel, location, site) has one current plan. Making a plan current when the scope already has one asks first, naming that plan and its owner: confirming moves it to History, where it is locked. The workspace lists current plans and alternatives (plans not made current, marked Alternative; \"Draft\" is only used for approval, meaning not yet submitted) under Active, and locked plans under History (marked Locked); a new plan opens as soon as it is created.",
      "4. In Plan Detail, manage supply: employee roster, new-hire classes (training -> nesting -> production), planned attrition, tactical HC, overtime, seats and ratios.",
      "5. Review requirement vs supply at interval, day, week or month; run what-ifs, scenarios, the hiring solver, risk bands and Monte Carlo; submit the plan for approval."
    ]
  },
  {
    id: "fte-demand",
    title: "FTE Demand Based Plans (New)",
    body: "For teams where the forecasting team shares FTE demand and planners manage supply.",
    bullets: [
      "Load demand in Settings › Data uploads › FTE demand for a scope (Business Area | Sub Business Area | Channel | optional Site, chosen in Settings › Scope). Plans of type 'FTE Demand Based' with the same scope use it automatically.",
      "Provide Productive FTE (on-task, before shrinkage), Total FTE (including shrinkage) or both. When one is missing it is derived: Total = Productive / (1 - shrinkage); Productive = Total x (1 - shrinkage). Editing either value in the grid recalculates the other.",
      "Granularity is detected from the file: interval (date + interval columns; Voice and Chat only), day (date), week (week column, or dates that are all the first day of a week) or month (month column or month-start dates). Back Office demand is never interval level.",
      "The plan is calculated at the grain the demand arrives in and rolls up to coarser views: interval demand (concurrent agents) -> hours = agents x interval length; day FTE = hours / paid hours per FTE per day (the plan's FT weekly hours ÷ working days per week, so day and week views agree); week FTE = hours / FT weekly hours; month FTE = hours / (weekly hours ÷ working days per week x the month's working days). The interval length is taken from the uploaded rows themselves (rows every 15 minutes are 15-minute intervals) and Settings › Interval minutes is only the fallback; the plan shows a note when the two differ. For outbound dialling, the agents' time on unconnected dial attempts counts in every interval, as it does in the day and week views.",
      "Upper summary: FTE Required (total), Productive FTE Required, Projected Supply HC, Projected Productive FTE, FTE Over/Under, FTE Over/Under vs Budgeted and Hiring Need.",
      "Forecast & Workload shows Productive and Total FTE demand, demand hours, Planned Shrinkage % and the Implied Shrinkage % when both values were supplied."
    ]
  },
  {
    id: "supply-model",
    title: "Supply: Roster, Hiring, Training, Attrition",
    bullets: [
      "Employee Roster (Plan Detail): each agent counts as 1 FTE (part-timers as FT/PT hours / FT hours). Training, nesting and production dates, LOA and terminate dates move people between states; an interim transfer or temporary promotion keeps the old team or role in the roster (the Old … columns): from the effective date to the day before the return or stop date the new one counts, and from the return or stop date the agent counts in the old team or role again; while the agent is in a team outside this plan, this plan does not count them, so add them to the other plan's roster; a permanent move changes the roster row and keeps its dates for reference; team leaders feed the TL/Agent ratio. Roles are read by whole words, plurals included (\"Team Leaders\", \"TLs\"): team leader, team lead, teamleader, TL or supervisor is a team leader (not supply); SME or subject matter expert is an SME (supply, also counted as SME Billable HC); trainer, QA, quality, HR, WFM, workforce management, real time analyst, RTA, AVP, VP, vice president or director is support (Support HC, not supply); anything else, including \"Case Manager\", \"Workforce Planner\" or \"Coach\", is an agent. Saving the roster lists the roles read each way. Settings › Role mapping sets your own role names; a plan reads it as in force today (or at its first day, for a plan that has not started). Actual Attrition and Actual New Hire HC count agents and SMEs only, and a leaver who left before their production start is a training loss (shown in class throughput), not attrition, as in Planned Attrition %. FT/PT status: FT, F/T or full time is full-time, PT, P/T or part time is part-time (\"Permanent Full Time\" is full-time); typed weekly hours win; a value that is neither (\"Permanent\") counts as full-time, and saving the roster says which values were read that way.",
      "New-hire classes: graduates are in training for the training weeks (no output), then nesting, then production. With 0 training weeks there is no training day: the class nests, or is in production, from its start day. The Hiring Plan Solver counts nesting output (training pass rate × nesting productivity) exactly as the plan does, so its \"residual after\" is the shortfall the plan shows once its classes are applied. Throughput Train % and Nest % reduce the cohort at each step; they are the only losses before production (attrition, flat or by tenure, starts at production).",
      "Ramp-up (Settings › Learning curve): each nesting week has a productivity % and an AHT uplift %. Productivity is a share of the person's own contracted hours, so a part-timer at 60% gives 60% of their part-time hours. Output = productivity ÷ (1 + AHT uplift). Example: 10 part-timers on 20 of 40 hours at 60% = 10 × 0.5 × 0.6 = 3 FTE of supply.",
      "SDA (phase 2) weeks follow nesting: people count fully in headcount but give the SDA productivity % (and AHT uplift) of their output until the SDA weeks end. With no weekly values set, nesting counts at 50% and SDA at 100%; a week past the last value uses the last value.",
      "Roster agents linked to a new-hire class (Class Ref) with no training/nesting/production dates of their own take the class's dates, so they ramp up with the class instead of counting as fully productive. Days between two phases are part of the ramp-up, for a roster agent and a class alike: after training ends they count at the first nesting week's productivity % (Settings › Learning curve for the scope), after nesting ends at the last nesting week's until production starts, and with no nesting they stay in training (no output) until production. The training and nesting Throughput % apply to planned classes only: a roster agent is a named person, so a drop-out is a terminate date.",
      "A week's or month's FTE and headcount are averages over its working days, closed holidays left out. Example: an agent whose terminate date is a Wednesday counts Monday and Tuesday, 2 ÷ 5 = 0.4 FTE that week (2 ÷ 6 in an operation open 6 days). Cost follows the same days.",
      "Working days per week (1 to 7, counted from Monday: 6 = Monday to Saturday) and open hours per day are set per team in Settings, and every page uses the team's own. Example: 480 items of 378 s a day is 50.4 h of work. Open 14 hours, 6 days (Back Office, Erlang model, 80% utilisation): 50.4 ÷ 14 ÷ 80% = 4.5, so 5 people × 14 h × 6 days = 420 h; at 30% shrinkage and 40 h a week that is 15 FTE. Open 12 hours, 5 days: 6 people × 12 h × 5 days = 360 h = 12.9 FTE. Open hours matter where people wait for work (Voice, Chat and the Erlang models); the Linear and TAT models depend on the workload only.",
      "Opening hours by weekday (Settings › Supply planning) are for a team whose days differ, or whose week is not Monday onwards: tick the open days and give each an opening and closing time. They replace the two numbers. A week's or month's contacts are then shared over the days by open hours, while people, FTE and cost count each working day the same. Example: 14 hours Monday to Friday and 9 on Saturday is 79 hours, so of 2,528 items a week 448 fall on each weekday and 288 on Saturday.",
      "Week starts on (Settings › Scope, with a Business Area chosen): the day the weeks of that business area start on, Monday unless changed. Its plans, exports and uploads then use those seven days and show each week by its first day. Each week keeps its place, so changing the day moves no saved weekly figure: with Sunday, the week of Mon 7 January becomes Sun 6 to Sat 12 January. Saturday and Friday also move the start back; Tuesday, Wednesday and Thursday move it on, to 8, 9 or 10 January. Pages that put business areas side by side (Operational Dashboard, All plans roll-up, Hiring) show the week's Monday for every area. Locked plans keep the start day they were locked with.",
      "Seats Required = (agents + trainees + team leaders) ÷ People per desk (Settings › Supply planning, 1 when every person has a desk). Example: 11 people, two to a desk = 5.5.",
      "People per desk from the shift schedule (Settings › Supply planning, for a team): Suggest finds the moment with the most people on shift in the last four weeks of the uploaded schedule, takes off the share working from home, adds spare desks (5% unless changed) and divides everyone in the schedule by those desks, rounded down to one decimal. Shift overlap counts: 3 people on 08:00-16:00, 2 on 14:00-22:00 and 1 on leave is 5 desks from 14:00 to 16:00, so with no spare desks 6 ÷ 5 = 1.2. Each site is counted by itself, as people cannot share a desk across sites. Use fills the box; nothing changes until you save. Teams that share a room can need fewer desks together than this gives for each.",
      "Headcount (Planned/Tactical HC) counts nesting staff in full; only Projected Supply is reduced by the ramp-up, which is why supply can be below headcount.",
      "Planned attrition applies to future weeks: the plan's Planned Attrition % (weekly) when entered, else Settings 'Planned attrition (annualised %)' / 52 (0 = no leavers), else, when that is blank, the plan's own business area's uploaded attrition history (the most specific upload for its scope, else the organisation-wide file's rows that name its business area; other business areas' rows and rows marked 'All' are never used). With Settings › Attrition by tenure set, each cohort uses its own tenure band instead (see Attrition by Tenure).",
      "Typing Planned Attrition HC (#) (leavers in heads) for a future week drives supply: it becomes that week's rate = leavers ÷ headcount in production just before the week (a typed Planned Attrition % wins if both are typed). Example: 20 agents and 2 leavers typed every week → 10%, 11.1%, 12.5%, 14.3% → 18, 16, 14, 12 agents. Leavers are a flow, so the row is added up at month grain (4 weeks × 2 = 8) and booked on each week's Monday at day grain. The row always explains the headcount movement, including a typed Planned/Tactical HC: 40 typed with 10% a week gives leavers 4.0, 3.6, 3.24 as 40 → 36 → 32.4 → 29.2. Attrition removes only people in production that week: if everyone leaves (leavers typed at or above the headcount, or 100%), the plan says so, and a class or joiner that reaches production later, or a Planned/Tactical HC typed for a later week, is not affected.",
      "Attrition erodes people from their production start: a joiner on the roster (linked to a class with Class Ref, or with their own training/production dates) keeps their full headcount through training and nesting, exactly like the class itself (losses before production are the throughput %).",
      "Tactical HC: typing a Planned/Tactical HC value for a week re-bases the projection from that week onward. Overtime hours add supply (hours / paid hours per FTE).",
      "Actual Agent HC (and BvA Actual FTE) count roster agents in production on each day up to today. For the week or month in progress the figure is the average over the working days elapsed so far, not over the whole period; future periods are blank.",
      "Paid hours per FTE per day always come from the plan: FT weekly hours ÷ working days per week (e.g. 37.5 h ÷ 5 = 7.5 h). The day, week and month views therefore agree.",
      "Holidays (Settings › Data uploads › Holidays) are closed or open. Closed (the default, also for holidays saved before the flag existed): staff are paid but not available that day, as if shrinkage were 100%, and weekly or monthly demand moves to the other working days (demand uploaded for that exact date stays). A week or month is then measured against the hours people can actually work: requirement FTE = hours ÷ (FT weekly hours × open working days ÷ working days). Example: 10 productive FTE of weekly work (400 h) with 30% shrinkage = 571 h; with a closed Wednesday the week has 32 available hours per FTE, so it needs 571 ÷ 32 = 17.9 FTE, the same as each of its four working days (571 ÷ 4 ÷ 8 h). 15 agents are 2.9 FTE short that week. Pay and cost still include the holiday. Open: the centre works as normal; the holiday only stops leave being placed on it. A status other than Open or Closed (or blank, which is Closed), or a date that cannot be read, stops the upload with the file's row numbers.",
      "Typed grid values are stored as overrides only where they differ from the computed value; clear a cell to remove its override."
    ]
  },
  {
    id: "tenure-attrition",
    title: "Attrition by Tenure",
    body: "New starters leave much faster than experienced agents. Settings › Attrition by tenure (for a business area, site or wider scope, effective-dated like every setting) holds a leaving rate for each tenure band; the default bands are 0–3, 3–6, 6–12 and 12+ months.",
    bullets: [
      "Turn it on with 'By tenure band' and type a rate for each band, per week or per year (a yearly rate is divided by 52, like the flat setting). Months become weeks at 52 ÷ 12, so 0–3 months = tenure weeks 1–13, 3–6 = weeks 14–26, 6–12 = weeks 27–52, 12+ = week 53 on.",
      "Every cohort ages week by week: roster agents from their Hire Date (or, if blank, their training/nesting/production start; no date at all = the longest-serving band), new-hire classes from their training start. That age picks the band; the band's rate is applied from the cohort's production start. Losses in training and nesting are the Throughput Train % and Nest % (Settings › Supply planning), so the two are never counted twice.",
      "Leave it on 'Flat rate' (the default) and nothing changes: plans keep the single Planned attrition %. Throughput % applies in training and nesting with either setting.",
      "A week where the planner typed a Planned Attrition % (or Planned Attrition HC) still uses that flat figure for everyone. The what-if Attrition Delta adds its points to every band.",
      "Plan › Attrition shows Planned Attrition HC (all leavers), Planned Attrition % (the effective rate for the whole team that week), and at the bottom Leavers by band, HC Before Planned Attrition and HC After Tenure Attrition.",
      "Suggest from history: with a business-area scope, the page counts leavers in the last 52 weeks with a hire and leaving date (attrition upload or plan rosters) and current agents by tenure in the plan rosters, and suggests rate = leavers in the band per week ÷ (agents in the band now + half the band's leavers). People who left before reaching production, and agents still in training or nesting, are left out: those losses belong in Throughput %. A row's production start is used when it has one; otherwise anyone within the first 4 training weeks + the scope's nesting weeks counts as not yet in production. Review the suggestion, then Save Settings.",
      "Worked example: a class of 20 goes straight into production on a Monday; 0–3 months at 3% a week, later bands 1%. After week 1: 20 × 0.97 = 19.4 (0.6 leavers). After 13 weeks: 20 × 0.97^13 = 13.46. Week 14 moves to the 3–6 month band: 13.46 × 0.99 = 13.32, so only 0.13 leave that week. The Settings chart shows the same curve for 100 hires (67.3 left after 13 weeks).",
      "With training: a class of 20 trains for 4 weeks with 80% training throughput. 20 × 0.8 = 16 reach production in week 4; then 16 × 0.97 = 15.52 in week 5 and 16 × 0.97² = 15.05 in week 6 (tenure weeks 5 and 6, still the 0–3 month band). Week 14 is tenure week 14, so the 1% band applies although they have been in production for only 10 weeks.",
      "Settings changes (only saved settings change plans): planners for the business area save BA/site scopes; organisation-wide (global or location) settings need a system administrator."
    ]
  },
  {
    id: "hiring-limits",
    title: "Hiring Limits in the Solver",
    body: "Settings › Hiring limits tell the Hiring Plan Solver what a site can actually run. Blank means no limit, so without them the solver behaves as before. A trainer, seat, class or maximum class size limit of 0 means no hiring.",
    bullets: [
      "Trainer capacity: the most trainees, and/or classes, in training at the same time. Classroom seats: the most trainees in classrooms at once. Classes already in the plan count against both.",
      "Maximum class size splits a large need into several classes; minimum class size rounds a small need up (the note says so) or, if even that does not fit, leaves the gap open.",
      "Minimum weeks between class starts, the allowed start weekdays (the class starts on the first ticked day of its week) and blackout weeks (no class starts) move classes to an earlier week; the note says 'brought forward N weeks'.",
      "Recruiting lead time: weeks from requisition to class start, counted from today, so no class is recommended to start sooner than that.",
      "How it works: for each short week, the ideal class starts training + nesting weeks earlier. If that start is blocked, the solver tries earlier weeks down to the earliest allowed start, adding classes until the week is covered. Whatever is left is reported with the limit that bound, grouped into week ranges, e.g. 'trainer capacity in weeks 10–14'.",
      "Class sizes are starters. They allow for the Throughput Train % and Nest % in force when the class starts, then for attrition from production on: the typed weekly % if given; else the plan's tenure bands; else the plan's planned attrition. Each class also shows the graduates expected to reach production. Applied to the plan, the classes close the gap they were sized for.",
      "Start weekday and SDA ramp-up: production starts on the class's start weekday, so a Wednesday start gives 5/7 of its first production week, and the SDA weeks give only their productivity %. The solver therefore starts the class that many weeks earlier, so it is at full output in the week it was sized for (e.g. Wednesday starts: one week earlier; SDA 2 weeks at 50%: two weeks earlier). When that is too soon, the class is sized up instead (10 FTE short in the first SDA week at 50% needs 20 starters), which leaves a surplus later: compare with overtime or agency in Close the gap. No class is ever dated before today: with Monday starts, a gap that needs this week's Monday start is reported as too soon.",
      "Worked example: 10 FTE short from week 6, 2 training + 2 nesting weeks, trainer capacity 6. The ideal class starts in week 2 but only 6 fit (they train in weeks 2–3). A week-1 start would overlap week 2, which is full, so the other 4 start in week 0. With a 1-week recruiting lead time week 0 is not allowed, so weeks 6 and 7 stay 4 FTE short and the result names 'trainer capacity' for those two weeks (shown as ISO week numbers with dates); a week-4 class closes week 8 onward.",
      "Sizing example: 20 FTE short from week 11, 4 training + 2 nesting weeks, 80% training and 90% nesting throughput: 20 ÷ (0.8 × 0.9) = 27.8, so 28 starters, of whom 20.2 are expected to graduate. With tenure attrition of 3% a week as well and the gap lasting 2 weeks after production starts, the class must still have 20 in the second week: 20 ÷ (0.8 × 0.9 × 0.97) = 28.6 → 29 starters.",
      "Recommend is read-only analysis (it never sends a plan back to Draft); Apply as classes adds the classes and does."
    ]
  },
  {
    id: "leave-calendar",
    title: "Leave and Training Calendar",
    body: "Settings › Leave and training calendar turns the annual leave allowance and scheduled training into weekly shrinkage, so busy and quiet leave weeks show up in the requirement.",
    bullets: [
      "Annual leave allowance: days per FTE per year, placed on the working days of the leave year (choose the month it starts). Public holidays from the Holidays list for the scope and non-working days get no leave.",
      "Monthly phasing gives each month a relative weight (2 = twice as much leave per day as 1, 0 = none). Leave peaks (e.g. school holidays) multiply the weight for their dates. Peak blackout periods allow no leave. 'Most of the team on leave on any day' caps a day; the excess moves to other days.",
      "Planned Leave % for a week = leave days placed in that week ÷ working days per week. Training % = Σ events (hours per FTE per week × share of agents × share of the week's working days covered) ÷ FT weekly hours.",
      "When a calendar is set, the channel shrinkage % in Settings is the Other shrinkage (breaks, sickness, coaching), and Planned Shrinkage = Other + Planned Leave + Training. Plan › Shrinkage shows the three rows under Planned Shrinkage %. No calendar = the flat % as before.",
      "Validation: the whole allowance is always placed over the year unless blackouts and the daily cap leave no room; then Settings and the plan's Shrinkage tab warn how many days cannot be placed.",
      "Worked example: 26 days, 5-day weeks, 2030 with New Year's Day as a holiday = 260 working days, so 0.1 day of leave per working day = 10% in a normal week. With 30% other shrinkage, Planned Shrinkage = 40%, and 10 productive FTE need 10 ÷ 0.6 = 16.7 FTE. Black out one week and the other weeks get 26 ÷ 255 = 10.2%; double the weight of one school-holiday week and that week gets 2 × 26 ÷ 265 = 19.6%.",
      "Training example: a 4-hour product briefing per week for half the team = 4 × 50% ÷ 40 h = 5% for that week; if it runs Wednesday to Friday only, 3/5 of that = 3%.",
      "The Settings chart previews the weekly leave and training % for a year (use the year buttons) before you save."
    ]
  },
  {
    id: "plan-options",
    title: "Plan Options Panel: What Each Option Does",
    body: "Open a plan and click Options (top right) to slide the panel in. Nothing in the What-If area changes the saved plan until you apply it; the tools further down are read-only analysis unless they say Apply.",
    bullets: [
      "Switch: jump to another plan in the same business area (closest matches first: same sub-area, channel and site).",
      "Compare: pick another plan in the business area and see both side by side, by Interval, Day, Week or Month (it opens at the grain you are viewing). The result lines the two plans up period by period, shows average FTE Required, Projected Supply and Over/Under with the difference, and lets you switch to 'Difference only', pick one metric, or include weeks only one plan covers.",
      "Changing many cells at once (lower grids, above each grid with input rows): Fill a row… sets one input row over a range of periods: the same value (TL ratio 12 for every week), a step change on a date (seats 120, then 150 from July 2027), a % change per period (overtime starting at 400 h, +2 % a month), or a copy of another row (a calculated row such as Seats Required, or the same row a year earlier where the plan has it; scale it with a %, e.g. 105 = 5 % more). Paste: copy a block of cells in Excel and paste it into an input cell; it fills from that cell to the right along the periods and down the rows. Calculated rows, locked cells (rates on non-working days at Day grain) and text that is not a number are left out. The decimal separator is read from the file or pasted block itself: a ';'-separated file, d.m.yyyy column headers or a value like 12,5 mean a decimal comma (1.250 is then one thousand two hundred and fifty); a value that could still be read two ways, such as 1.250 with nothing else to tell, is left out and named. A % sign is read in the row's own unit: 12% in a percent row (Shrinkage, Efficiency, Planned Shrinkage %, Planned Attrition %) is 12, the same as typing 12; a % in any other row (hours, calls, seats) is refused, whether typed, pasted or uploaded. Date headers are read in one order for the whole file (day/month or month/day); a file whose dates fit the grid both ways is refused: save it with dates as yyyy-mm-dd, as downloaded. Download inputs (CSV) gives the grid's input rows at the grain shown (one column per week, month or day); edit them in Excel and Upload inputs (CSV): blank cells leave the grid as it is, and rows or columns the grid does not have are listed, not guessed. All three only change the grid: the cells count as unsaved changes, so you review them and press Save, and they are saved exactly as if typed (a Month value is spread onto its weeks as described below). Most input rows already default from Settings (planned attrition, shrinkage, TL ratio and so on) for every week, so type or fill only the weeks that differ.",
      "Typing into the grids: the white input rows (overtime, planned attrition, seats, budgeted HC and so on) can be typed at Week, Month or Day. Plans are stored by week, so a Month or Day value is spread onto the weeks. Rates and levels (%, AHT, FTE, headcount, ratios, seats) apply to every week of the month; a week shared by two months gets the working-day-weighted mix of both months, so the month you did not type can shift slightly too (after saving, the page says which month also changed; type both months to fix both). Totals (volume, hours, leavers, Planned Attrition % — the share leaving in the period) read back as typed: a week shared with a month you did not type keeps its value (so that month does not move), its part in your month is taken off, and the rest is split over the month's other weeks by working days, closed holidays excluded. Example: 220 overtime hours in March 2027 with Good Friday closed; the week of Mon 29 March has 100 h (60 h of it on its 3 March days): the other 160 h go to the 19 working days of 1–26 March (8.42 h a day: 42.1 h in each of the first three weeks, 33.7 h in the Good Friday week), March shows 220 and April keeps its 40 h. If March and April are typed together, the shared week takes both months' parts. Leavers and Planned Attrition % are booked on each week's Monday, so a week counts wholly in the month of its Monday. If a month has no week of its own in the plan, or the total is smaller than the kept parts, it is spread over all its weeks by working days instead. A Day value changes its week: a rate moves the week by the change ÷ the week's working days (seats 12 → 16 on one day of a 5-day week = 12.8), a total adds the difference (10 h → 25 h on a day adds 15 h to the week), and the day then shows the week's average, because weeks are spread evenly over their working days. In a week with no value yet, a rate or level typed on a day becomes the week's value (100 seats typed on Monday of a blank week = 100 for the week; two days typed = their average), as a Month edit of a blank month does. Clearing a value back to the calculated one is done at Week grain.",
      "Saving: Save sends only the cells you changed, at the grain you typed them; an Unsaved changes badge next to Save counts them. Changing grain, tab, view or plan, following a link or closing the tab with unsaved cells asks first: Save, Discard or Cancel. Your personal what-if never becomes plan values. The roster is sent only when you changed it; if a colleague saved the roster after you opened the plan, your save is refused (nothing of theirs is lost) and you can load their version and make your change again. Notes and the bulk upload list are saved as you add them, so two people adding at the same time both keep theirs.",
      "View range: show only the weeks between two dates in the grids. Display only; no data changes.",
      "Save as: copy this plan under a new name (as a draft) to try ideas without touching the original.",
      "Export: download the plan's grids to Excel.",
      "Extend: add weeks to the end of the plan.",
      "Delete Plan: asks for confirmation, then removes the plan with its roster, classes, notes and scenarios. This cannot be undone from the app.",
      "View grain (Interval, Day, Week, Month) is on the plan's top bar, above the upper grid. In the Interval view (Voice and Chat), the requirement comes from your interval FTE demand upload (or interval volume and AHT for volume plans); the shift schedule only adds Scheduled Agents for comparison. The date list marks the days that have interval demand, and the view opens on one of them. In a blended plan, a Voice or Chat channel with only day totals is shown too: its day is sized as on the Day view (the same queue in each interval of its open hours, Settings › open hours per day) and placed from the day's first interval of data (08:00 when there is none). A channel whose data comes every 30 minutes on a 15-minute grid counts in both 15-minute slots: its agents and FTE in each, its contacts, gross and deflected volume split between them; FTE-demand plans likewise.",
      "Live What-If dials: Forecast Delta % (called FTE Demand Delta % on FTE Demand plans) scales demand up or down; FTE Demand Delta (± FTE) adds or removes a flat number of FTE in every period; AHT/SUT Delta % changes handling time (on FTE-based plans it scales the FTE in proportion, since more time per item means more FTE); Shrink Delta adds shrinkage percentage points; Attrition Delta adds percentage points to the weekly attrition rate (0.1 ≈ 5% a year more leavers). Click Apply What-If to see the effect, Save current dials to keep it as a scenario, and Compare scenarios to see several side by side. An applied what-if is a personal view: only you see it, and it never changes the plan. Compare, export, roll-ups, the hiring solver and the workspace cards always use the plan as saved.",
      "Back Office handling time: Back Office SUT (standard unit time per item) is usually far longer than voice AHT, so Settings › Channel parameters › Back Office has its own Default SUT, used when the volume upload has no SUT column. Voice, Chat and Outbound use the general Default AHT. Ramp-up AHT uplift % is set per channel scope in Settings › Learning curve.",
      "Plans with several channels: each channel uses its own Channel parameters (for example utilisation and shrinkage of Back Office come from the Back Office scope, those of Voice from the Voice scope). Settings the channels share, such as open days and hours, hours per FTE, Default AHT and the service level target, come from the plan's first channel.",
      "Rebalancing dials: Cross-Skill Efficiency % (how productive borrowed staff are), Max Lend % (most of a team you will lend), Apply backlog to next week (Back Office: adds the projected carried backlog to the requirement), Enable cross-skill borrowing/lending and Lock Critical Teams (never lend from them). Preview Rebalance shows the suggested moves without changing anything. Borrowing and lending happen week by week: in each week, teams with spare FTE lend at most Max Lend % of it to teams short in that same week, and a borrowed FTE delivers Cross-Skill Efficiency % of an FTE. A surplus in one week never offsets a shortfall in another. The moves are the greedy weekly matches (largest shortfall first; donors in the same business area, then the same channel, then the largest spare first), summarised per pair as the average lend over the plan's weeks, the peak weekly lend and the number of weeks. A team only lends to teams it may lend to under the cost optimiser's rule: the same channel at the same site, or teams sharing a Cross-skill group (Settings); tick Allow lending to the same channel at other sites to drop the site. Only the current and future weeks count. Pre-/post-rebalance shortfall and hiring saved are weekly figures averaged over the weeks (peaks shown too). Example: teams A and B both need 50 FTE; A has 40 for 6 weeks then 60, B the reverse. Each week one team is 10 short and the other lends 60% × 10 = 6 FTE = 5.1 effective: shortfall 10, saved 5.1, still short 4.9 every week; the moves are A→B and B→A, 6 FTE at peak, 3.0 on average over 12 weeks.",
      "Saved Scenarios: type a name and click Save current dials. Apply puts a scenario's dials back; Delete removes it; Compare scenarios opens a table of every scenario against the baseline (no dials), with the difference under each value.",
      "Risk-Based Staffing: Compute risk band shows the FTE you would need to staff for busier-than-forecast weeks (P50, P75, P90). Demand CV is a fraction (0.12 = 12%; a value above 1 is read as a percentage, so 12 also means 12%). Leave it blank to use 10%; it is not estimated from forecast accuracy.",
      "Hiring Plan Solver: enter training weeks, nesting weeks (blank = the plan's Settings › Nesting weeks, 0 included), buffer % and weekly attrition %, then Recommend hiring plan. It suggests class start dates and sizes that close the shortfall in time, within the site's hiring limits (Settings › Hiring limits). Weeks it cannot close are listed with the limit that stopped it, e.g. 'trainer capacity in weeks 10–14'. Short weeks that come before a class starting at the earliest allowed start could be productive are listed separately: cover those with overtime, borrowing or other levers. Apply as classes adds the suggestions to the New Hire tab.",
      "Monte Carlo (Demand Risk): Run simulation draws thousands of possible demand levels from the same demand model as the Risk Band (lognormal: the forecast is the most likely level, demand cannot go below zero, spread = Demand CV or 10%). Each draw applies one level to every current and future week, and counts as covered only if supply covers the requirement in EVERY one of those weeks: a surplus in a quiet week cannot staff a busy one. For plans whose requirement grows in proportion to demand (Back Office, FTE demand, billable), the requirement is scaled; for queue-sized plans (Voice, Chat, Erlang Outbound or Back Office) the plan is recalculated at a range of demand levels, because a queue needs proportionally fewer agents as it grows and adds them in whole agents. The headline is P(every week covered); the table shows each week's chance of being covered, its P90 requirement, and the expected number of short weeks. Required P50/P90/P95 are for the peak week; P50 is the plan itself. Example (a proportional plan): 10 FTE needed in weeks 1–6 and 30 in weeks 7–12, supply 25, CV 10% → covered only when demand is at most 25 ÷ 30 = 83% of forecast: about a 3% chance (weeks 1–6: 100%, weeks 7–12: about 3% each); peak-week P90 = 30 × 1.14 = 34.1 FTE. Example (a small Voice queue, about 6 agents per interval, supply 12.5 FTE, CV 20%): about a 95% chance of covering every week; scaling the requirement in proportion would have said 78%.",
      "Segment: an optional label (e.g. Tenured, Spanish, Premier) used to filter plans in the Planning Workspace. It does not change any numbers.",
      "Approval: planners click Submit for approval and can Withdraw submission while it waits. Admins for the business area Approve, Reject or Reopen; whoever submitted a plan cannot approve or reject it. (Trying this on a local copy with sign-in disabled: every request is the same person, so a second admin is needed; the README explains how.)",
      "Top-Down Allocation: enter a business-area target (a hiring number or an FTE cap), choose the basis (Required FTE, Shortfall, Supply FTE or Equal split), tick Whole numbers if needed, then Allocate to see each team's share. Read-only.",
      "Cross-Skill Optimiser: Optimise transfers shows the same weekly moves as Preview Rebalance with how many stay within the business area or channel, the peak weekly lend and the shortfall left. It is a greedy match among the teams allowed to lend to each other (the cost optimiser's rule: same channel and site, or a shared Cross-skill group), preferring the same business area, then the largest spare (not a cost-minimising solver). Uses the rebalancing dials above. Read-only.",
      "Data sources: Show lists which uploads feed this plan, how many rows and which dates they cover; Refresh reloads that list after a new upload."
    ]
  },
  {
    id: "ops-hub",
    title: "Operational Dashboard (Hub)",
    bullets: [
      "One filter bar (Business Area, Sub Business Area, LOB, Location, Site, Plan type, dates, grain) drives every tab: Capacity, Hiring, Attrition & Shrinkage, Budget vs Actual, Cost and Data freshness. The Cost tab shows the cost of the filtered plans for the date range (only the days inside it: a week or month cut by the range is marked as part of one, and the total is the same at every grain) by day, week, month, quarter or year, per business area and per plan, in the reporting currency. Like every dashboard tab it covers plans of record; the plan page's Cost link opens it filtered to that plan's scope and dates: planners and admins of a business area see its costs, system administrators see every business area, and other business areas are named but left out.",
      "Click a bar or slice to filter the whole dashboard; each active filter shows as a chip you can remove. Plan names link through to the plan.",
      "The address bar holds the current view, so Copy link shares exactly what you see. Save view keeps named views in this browser.",
      "Every chart has PNG and CSV export. Compare scenarios (Capacity tab): pick a plan and 2 to 4 scenarios (the baseline counts as one), choose what to chart (over/under, required, supply, hiring need) and read the summary table — averages, peak hiring need, weeks short and each scenario's What-If settings, with differences against the first one ticked.",
      "Alerts: the bell in the top bar shows how many alerts are active across the plans you can see. Kinds: shortfall above the threshold in the next 12 weeks, projected supply off budget by more than the threshold %, hiring below the achievement threshold, stale shrinkage, FTE demand missing or running out within 4 weeks, and data-quality problems in the last load of a data set. Demand that covers the plan to its last week is never reported as running out. Data freshness lists them all with filters by type.",
      "Snooze an alert for 7 or 30 days; it is hidden only for you, and comes back early if its numbers change (for example the shortfall grows). Show snoozed lets you restore one.",
      "Thresholds are in Default Settings › Dashboard alerts. Saved with the Global scope they are the organisation default; saved for a business area, LOB or site they apply to that team's plans."
    ]
  },
  {
    id: "hiring",
    title: "Hiring Cadence (HR)",
    bullets: [
      "What to hire comes from the capacity plans: the new-hire classes planners add in each plan (New Hire tab) and the remaining hiring need after those classes. Nobody re-keys it. The remaining hiring need counts the current week and later only; the weekly chart still shows the past weeks of the window.",
      "HR users (role capacity.recruiter) record results per class: requisitions, offers, offers accepted, joined, early drop-outs and join date, either in the table or by uploading the downloaded template. They can view everything else but cannot change plans, settings or uploads.",
      "Recruitment achievement % = joined ÷ planned, for classes whose training has started. In pipeline = accepted offers not yet joined for classes that have not started.",
      "Class status: on track at 95% or more, watch at or above the alert threshold (default 80%), at risk below; upcoming classes more than 4 weeks out with no offers yet show as Upcoming.",
      "Recorded joiners replace the class's planned starters in the plan's supply, so the capacity plan, roll-ups and dashboard update automatically. Early drop-outs are the people who have left the class during training so far: they replace the training loss the Throughput Train % expects rather than add to it. Example: 20 joined, Throughput Train 80 % (4 expected losses), Nesting 90 %: with 5 early drop-outs all 15 left graduate (15 × 90 % = 13.5 in production); with 2, 2 more losses are still expected, so 16 graduate (14.4). Once training has ended, everyone still in the class graduates."
    ]
  },
  {
    id: "deflection",
    title: "Automation and Self-Service Deflection (New)",
    body:
      "A deflection initiative (a chatbot, IVR self-service, a web form…) removes a share of one channel's forecast from its start date, ramping up to a target. Plans show how much demand it removes and how many FTE and how much money that saves. With no initiative nothing changes.",
    bullets: [
      "Where: Settings › Automation & deflection. Each initiative has a name, a business area (optionally one sub business area and/or site; blank = all), the channel it deflects, a start date and optional end date, a target % of volume, a ramp (weeks from the start to the full target, linear or S-curve: slow start, fast middle, slow finish) and a note (e.g. which contact types or segments it covers). The form shows the ramp as a chart. Everyone in the business area can see initiatives; planners there can add, change and delete them. If someone else changed an initiative after you opened it, your save is refused with a message to reload (nothing is overwritten). Like a Settings change, saving one changes the numbers of matching plans but does not send approved plans back to Draft.",
      "Ramp: rate on a day = target × t, where t = days since the start ÷ (ramp weeks × 7), capped at 1 (S-curve: target × (3t² − 2t³)). Nothing before the start date or after the end date.",
      "Several initiatives on the same channel multiply rather than add: combined = 1 − (1 − a) × (1 − b) × … Two bots at 20% and 10% remove 1 − 0.8 × 0.9 = 28%, because the second only sees what the first left.",
      "Channel shift (optional): a share of the deflected contacts moves to another channel instead of disappearing (e.g. 30% of deflected calls become chats). Plans of that channel in the same scope gain those contacts, handled at that channel's own AHT, concurrency and utilisation (or at a handling time you give), so the net saving can be partial.",
      "What it applies to: only the forecast (MTP) — Volume plans' volume, Billable Hours plans' hours, Transaction plans' transactions, FTE Based and FTE Demand plans' FTE — before the requirement is calculated, at every grain (interval, day, week, month) so a week is always the sum of its days. Never actuals, tactical forecasts or weeks before the current week. Start and end dates must fall between 2000 and 2100. A Billable Hours, FTE Based or Transaction plan with several channels applies each channel's initiatives to that channel's part of the work: its share of the uploaded hours / FTE / transactions that week, or an equal share when the week only has typed values (e.g. Voice and Chat, 1,000 typed hours, a 50% Voice bot: 50% × 500 = 250 hours deflected).",
      "On the plan: Forecast & Workload gets Gross Forecast Volume (before deflection, including contacts shifted in), Deflected Volume (#), Net Forecast Volume (what the requirement uses, = Forecast) and Deflection %; a plan receiving shifted contacts also shows Channel Shift In (#). (Billable Hours plans show Gross/Deflected/Net Billable Hours, FTE plans Gross/Deflected/Net FTE Demand.) The summary gets FTE Saved by Deflection = requirement without any initiative − requirement now (negative on a plan that only receives shifted work). Planners and admins also see Cost Saved by Deflection = the week's FTE saved × the daily cost per FTE on each day of the week. A card above the cost section reads e.g. \"Deflection saves 5.3 FTE a week on average, £191,000 in total, over the next 52 weeks of this plan (to its end, at most 12 months)\"; on FTE plans its deflected total is in FTE-weeks.",
      "Testing other outcomes: the What-If dial Deflection Delta (% pts) moves every initiative's target by that many points, keeping its ramp: −5 asks \"what if the 15% bot only reaches 10%?\". Like every what-if it is personal and starts at the current week; save it as a scenario to compare (the scenario compare shows the average FTE saved). The plan of record, exports, roll-ups, the solver and close-the-gap (whose requirement is already net) use the saved initiatives only.",
      "Roll-ups add FTE Saved by Deflection across plans, so a voice plan's saving and a chat plan's added work net out. Baselines keep the initiatives, and Drift shows any change to them under its own driver, Deflection.",
      "Worked example: 10,000 calls a week, AHT 300 s, occupancy cap 85%, shrinkage 30%, 40-hour weeks. A chatbot starts Monday 1 April with a 15% target and an 8-week linear ramp (56 days), and 30% of the calls it deflects become chats. Week of 1 April: 2,000 calls a day and day k of the ramp removes 15% × k ÷ 56, so Monday–Friday remove 2,000 × 0.15 × (0 + 1 + 2 + 3 + 4) ÷ 56 = 53.6 calls. From 27 May (day 56) it removes the full 1,500 calls a week, leaving 8,500. FTE saved = 1,500 × 300 s ÷ 3,600 ÷ 0.85 ÷ (1 − 0.30) ÷ 40 h = 5.25 FTE. The chat plan gains 30% × 1,500 = 450 chats; at a 600 s chat AHT with 1.5 concurrent chats, 85% utilisation and 30% shrinkage that is 450 × 400 s ÷ 3,600 ÷ 0.85 ÷ 0.70 ÷ 40 = 2.10 FTE, so the net saving across both plans is 5.25 − 2.10 = 3.15 FTE. At £36,400 a year per FTE (£100 a day), the voice plan saves 5.25 × £700 = £3,676 a week once fully ramped."
    ]
  },
  {
    id: "governance",
    title: "Baselines, Drift, History and the PDF Pack",
    body:
      "A baseline is a frozen copy of a plan: its summary and lower grids at week and month grain, plus the inputs behind them (demand, roster headcount without personal details, new-hire classes, attrition and shrinkage, settings versions). Drift shows how far the plan has moved since a baseline and why.",
    bullets: [
      "When a baseline is taken: automatically every time a plan is approved (an approval baseline, kept for good), and whenever a planner in the plan's business area clicks Take baseline on the plan's Baselines & Drift tab (a named, manual baseline such as \"Budget 2027\" or \"Q1 reforecast\"). A plan can hold up to 50 manual baselines; business-area admins can delete ones no longer needed. A baseline keeps the dated inputs from a year before the plan starts to its end (all the calculation looks at). Taking a baseline is not an edit: a submitted or approved plan stays as it is.",
      "Drift (Baselines & Drift tab): pick a baseline and Week or Month. For each period you see the change in FTE Required, Projected Supply and Over/Under (Over/Under = supply − required, so its change = change in supply − change in required), a chart (bars for required and supply, line for over/under; focus it and use the arrow keys to read each period), the key inputs side by side and the recorded changes made since the baseline.",
      "What changed (sequential substitution): starting from the baseline inputs, the drivers are switched one at a time to their values now, in this order — plan dates and weekly hours, volume / FTE demand, AHT/SUT, shrinkage (including the leave and training calendar), occupancy and model settings, deflection initiatives, roster, hiring classes, attrition (flat or by tenure), overtime, other inputs (budget, seats, ratios, hiring limits) — and the plan is recalculated after each switch. The change at each step is that driver's effect, so the effects always add up exactly to the total. \"Passage of time\" is the baseline recalculated today minus the baseline as stored (weeks that have become actuals, calculation updates).",
      "Worked example: at the baseline the forecasting team's productive demand was 14 FTE a week and shrinkage 30%, so FTE Required = 14 ÷ (1 − 0.30) = 20; the roster had 18 agents, so Over/Under = 18 − 20 = −2. Now demand is 21 FTE, shrinkage 40% and the roster 22. Volume first, at the old shrinkage: 21 ÷ 0.70 = 30, so volume adds +10. Then shrinkage: 21 ÷ 0.60 = 35, so shrinkage adds +5. Roster adds +4 to supply. Total: required +15 (20 → 35), supply +4 (18 → 22), Over/Under −11 (−2 → −13).",
      "Volume and AHT in volume-based plans are split by matching upload rows on date and interval: volume is priced at the baseline AHT first, then the AHT change at the new volume. E.g. 1,000 → 1,200 items and 600 → 720 seconds: the workload grows by 1,200 × 720 − 1,000 × 600 = 264,000 item-seconds, of which 200 × 600 = 120,000 is volume and 1,200 × 120 = 144,000 is AHT.",
      "Compare (Options › Compare) can also put a baseline of this plan on the comparison side, at week or month grain.",
      "History tab: who changed what and when, in plain language — plan details (old → new), grid cells typed into (old → new value, or back to the calculated value), roster and new-hire class changes (added, removed, changed fields), approvals with their notes, baselines, hiring results and shared scenarios. Filter by type, person and dates; pick Reference data to include settings and uploads that feed the plan. Personal what-ifs are never recorded. Viewers and recruiters see roster changes as \"Employee 1, 2 …\" and only the fields the calculation uses (role, FT/PT, status, dates, business area, site) plus any columns a system administrator made visible; every other field shows as (hidden). Colleagues who made a change are named (with a \"renamed\" marker if their chosen name differs from their sign-in name).",
      "PDF pack (button in the plan header, and on a business-area roll-up): a leadership pack built on the server with the plan's saved values (never a personal what-if; the cover says whether it is the plan of record) — cover with scope, status and approval, key figures, required vs supply chart, over/under by month, hiring plan, the largest shortfall weeks, drift vs the last approved baseline (or the latest baseline if never approved) with the driver table, and notes. The roll-up version adds a line per plan. Anyone who can read the plan can download it; it is not an edit. It contains no employee personal details (no employee ids, roster names or contact details such as e-mail); the names of colleagues who own, approved or wrote notes on the plan are shown."
    ]
  },
  {
    id: "ba-optimiser",
    title: "Business-Area Cost Optimiser (New)",
    body: "Capacity Roll-up › pick a business area › Optimise cost. Close-the-gap prices one plan at a time; the optimiser looks at every current plan of the business area together (optionally one sub business area, LOB or site) and finds the cheapest mix of hiring, overtime, agency and lending people between teams that covers each week up to the coverage target you choose (100% of the requirement by default, or e.g. 95%). It covers as much as possible first, and among the ways to do that takes the cheapest. It is analysis only: running it changes nothing and an approved plan stays approved. Costs are shown only to planners and admins of the business area.",
    bullets: [
      "Hiring: classes of whole people, started no earlier than today + the recruiting lead time, never in blackout weeks, within class size min/max and the minimum weeks between starts. When a site is at its limit of concurrent classes, a class the run recommends can still be made larger, within class size, trainers and seats. Trainer capacity, classroom seats and concurrent classes are shared by all plans at the same site: classes already planned by every current plan at the site count, in any business area and whether or not the plan is in this run (only the number of trainees and classes per week is read from other business areas, nothing else). A class costs the cost per hire for every starter (drop-outs included), trainee pay through training and nesting, and salary from production to the end of the plan; its graduates stay and erode with the plan's attrition, so one hire covers many weeks.",
      "Overtime: up to the max overtime % of contracted worked hours less the overtime already planned, at the overtime rate. Agency: at the agency rate, from the agency lead time on. Overtime and agency are bought in worked hours: in a week with a closed holiday one FTE short is the hours of its working days (e.g. 4 × 8 = 32 h, not 40 h), which is what the plan counts when you type those hours.",
      "Lending: a team with spare people (supply above 100% of its requirement) lends up to Max Lend % of them to a compatible team. By default teams are compatible only with the same LOB/channel AT THE SAME SITE. A Cross-skill group (Settings › Default Settings › Cross-skill group) puts teams together whatever their site or country: teams sharing the group lend to each other. The page's 'Allow cross-site lending' switch (off by default) lets same-LOB/channel teams at other sites lend too, for that run. Each lent FTE gives Cross-Skill Efficiency % of an FTE. Locked Critical Teams never lend. Lending costs nothing extra by default (those people are paid anyway); give a 'Loan cost per FTE-week' (recharges, travel) and it is added for every FTE-week lent, shown on the Lending line of the cost breakdown.",
      "Weeks that cannot be covered are reported, never dropped, with the constraint that stopped them (e.g. training and nesting lead time, overtime cap, agency lead time, trainer capacity). New hires in post never pass the plan's largest gap that a new class can reach, rounded up to whole people: 4 FTE short means 4 starters (5 if one in ten drops out), even though they give less while nesting. A week that is still short then says 'new hires limited to the largest gap'; use overtime, agency or a loan for it. A class can still start to replace leavers, and a class is never smaller than your minimum class size. 'Must cover where possible' leaves the fewest FTE-weeks unmet within these limits, whatever they cost; 'Price unmet FTE-weeks' lets you give it a value (e.g. the cost of lost service), so a week is left short when every lever costs more than that.",
      "The result shows total cost and cost by lever, what to do per plan and week (classes to start, overtime hours, agency FTE, loans), the unmet weeks, and a comparison with plan by plan (the sum of each plan's own close-the-gap blend with the same levers and target): lever cost and unmet FTE-weeks for both. With 'Price unmet FTE-weeks' both sides may leave a week short at the same price and the saving compares totals including that price. With 'Must cover where possible' the saving is shown only when both cover the same FTE-weeks; otherwise it says 'Not comparable' and how many more or fewer FTE-weeks the optimiser covers. Running takes at most the time limit plus a few seconds to read the plans; if the limit is reached the best plan found so far is shown with a note and how far from the best possible it may be.",
      "Apply (planners of every plan touched, after you confirm): writes the recommended classes as tentative new-hire classes (source 'ba-optimiser', with the plan's own training and nesting weeks) and, if ticked, adds the recommended overtime hours to each week's Overtime Hours (#) input. This is an edit, so submitted or approved plans go back to Draft. Agency and loans have no input row: they stay recommendations to arrange yourself. A result can be applied once: afterwards (or when a plan changed since the run) Apply is off until you run the optimiser again, and changing any setting on the page clears the result. The confirmation lists exactly what will be written, and the message afterwards says what was.",
      "Worked example: Team A is 10 FTE short for 12 weeks; Team B, same LOB, has 10 spare. Overtime costs £1,500 per FTE-week (capped at 1 FTE), agency £1,200. Plan by plan, A would use agency: 10 × £1,200 × 12 = £144,000. The optimiser lends 60% of B's spare = 6 FTE, worth 6 × 85% = 5.1 FTE, and buys agency for the other 4.9: 4.9 × £1,200 × 12 = £70,560, so it saves £73,440 (A and B are at the same site; at different sites only with a shared Cross-skill group or 'Allow cross-site lending'). At a 95% target A needs 0.95 × 20 − 10 = 9 FTE, so agency drops to 3.9 FTE (£56,160). With a loan cost of £100 per FTE-week, the 72 FTE-weeks lent add £7,200 (total £77,760). Priced unmet at £1,100 per FTE-week (hiring off): agency (£1,200) and overtime cost more than leaving a week short, so the optimiser leaves 4.9 × 12 = 58.8 FTE-weeks unmet (£64,680) and plan by plan leaves all 120 (£132,000): it saves £67,320."
    ]
  },
  {
    id: "rollup",
    title: "Capacity Roll-up and Charts",
    bullets: [
      "Capacity Roll-up (sidebar) adds up current plans (the plan of record per scope) by Business Area › Sub Business Area › LOB › Site, or by Location › Site. Alternatives are never added in: every roll-up, the Ops dashboard, alerts, rebalancing, top-down allocation, the optimiser and site trainer load use current plans only, and a roll-up says how many alternatives it left out. Click a row to drill down; the breadcrumb takes you back up. The URL keeps your position, so a view can be bookmarked or shared.",
      "Net over/under nets surpluses against shortfalls. Hiring need adds up each plan's own shortfall, because people cannot always move between plans, so it can be positive even when the net is a surplus.",
      "You only see plans your role allows; a roll-up never includes plans outside your business areas.",
      "Plan Detail: the Upper Summary has a Table / Chart switch (your choice is remembered). The chart shows required vs projected supply, the shortfall band and hiring need; hover, tap, or focus it and use the arrow keys to read each period. Each grid row also shows a small trend line.",
      "The Interval / Day / Week / Month switch in the plan header changes the grain (Interval is for voice and chat only).",
      "View (plan header): switch from This plan to a roll-up of every current plan in the same sub business area, business area, location or site. The upper and lower grids then show the combined figures (counts summed, AHT volume-weighted, service measures (Projected Service Level, ASA, SL gap and abandon %) weighted by each plan's contacts (forecast contacts; connected contacts for outbound), as a plan does from interval to month; other work rates such as shrinkage and occupancy FTE-weighted; people rates are headcount-based: attrition % = total leavers ÷ total Planned/Tactical HC, TL/Agent ratio = total agents ÷ total team leaders, planned rates headcount-weighted), read-only, with links to the plans included. Viewing a Save-As alternative or a history plan this way counts it in place of its scope's plan of record (the roll-up if that plan were adopted), never on top of it; the header names the plan it replaces.",
      "Planning Workspace: plan-type chips appear automatically when more than one plan type exists; dimension set-up has moved to Settings › Plan dimensions.",
      "Theme: choose Light, Dark or System from the user menu (top right)."
    ]
  },
  {
    id: "settings-uploads",
    title: "Settings and Data Uploads",
    bullets: [
      "Settings has a section menu: Scope & effective date, Channel parameters, Learning curve, Supply planning, Attrition by tenure, Hiring limits, Leave & training calendar, Rebalancing, Dashboard alerts, Cost, Automation & deflection, Data-quality checks, Data uploads, Plan dimensions and My notifications. Channel parameters shows one channel at a time (Voice, Back Office, Chat, Outbound); when the scope is a team, it locks to that team's channel.",
      "Saved settings apply from the start of the week you save in (the business area's own first day), by your own calendar, wherever you are (a save late on Sunday evening in New York or early on Monday in India or Sydney lands on the right Monday); the server also snaps any effective date to its week, because plans read settings week by week. A save changes only the settings you changed (with any settings that must stay consistent with them, such as the nesting weeks and their curve): everything else keeps coming from the wider scope, so a later change to Global still reaches a team that changed only its shrinkage. At a team or location each field says whether it is set here or comes from Global, the location or the team; 'Use inherited' stops overriding it (through the API, a setting sent as null is cleared and then comes from the broader scope or the default). A dated version can be removed through the API (POST /api/forecast/settings/delete); the earlier version then applies again. Dates on the plan page (the interval view's day picker, Extend plan) are calendar days and show the same in every time zone: a one-week plan from Monday 7 January offers Mon 7 to Sun 13 January.",
      "Choose the scope first (Global, Location, or Business Area › Sub Business Area › Channel › Site). Parameters and uploads are saved to that scope.",
      "Data uploads: pick what you are updating — Volume & AHT/SUT, FTE demand, Billable hours / transactions, Budget, Holidays, Shift schedule (optional) or Headcount hierarchy — then download the template, upload your file, check the preview and save. Replace deletes what is saved for that scope and keeps only the file; a warning asks you to confirm first. Append adds the file's rows and updates the ones that are already there; everything else stays. A file with volumes far above the rest, or that would need more than 10,000 agents, is listed before it is saved: Save anyway, or Cancel and check the file. Excel files are .xlsx; the old .xls format is not supported. Dates written with numbers only (03/04/2027, 13-04-27, 13.04.2027) are read in one order for the whole file: a date such as 13/04 or 04/13 settles it; a file whose dates all fit both orders is read in the organisation's Date order of uploads (Settings › Data-quality checks, day/month unless changed) and the check says so; a file mixing both orders is refused. yyyy-mm-dd is always safe. The same rule reads every upload: holidays, leaver and raw shrinkage files, the date column headers of a shift schedule, a plan's Employee Roster upload, and the data-quality preview before you save. AHT and SUT are in seconds; mm:ss (05:30) is read as seconds too, and a column named \"AHT (min)\" or \"SUT (min)\" is read in minutes. A file whose average AHT is under 20 seconds is saved with a warning that it looks like minutes. An interval file in local time that covers the autumn clock change may list the repeated hour twice: that one day's hour is added together into one slot, with a warning; any other repeated row is still refused.",
      "Shift schedule (optional): who works which hours on which day. It is used only for scheduled-vs-required agents in the interval view of voice/chat plans and to map leavers to business areas in attrition uploads. It is not a plan's Employee Roster tab, which is the headcount list the plan counts as supply. The business-area column (and the other ID columns: BRID, Name, Team Manager, Sub Business Area, LOB, Site, Location, Country) can be written in any case or spacing (\"Business area\", \"BUSINESS AREA\"); it is saved under its standard name. Settings shows the first 50 rows and how many there are.",
      "Volume and billable figures for the same dates live together: Append changes only the columns in your file. Each row keeps its own grain, so one dataset can hold daily rows for the coming weeks and monthly rows further out: a month row (month column, or month-start dates a month apart) is spread over that month's working days, e.g. 20,000 items for February 2030 (20 working days) = 1,000 a working day. Figures roll up: intervals to their day, days to their week and month (Back Office starts at the day). Where a finer row covers a day, a day, week or month total for that day is not added on top: a month total beside daily rows is used only for the days with no daily row. Billable columns follow the same rule: hours and transactions are spread and added up; billable FTE is a level, so five daily rows of 10 FTE are 10 FTE for the week (not 50) and a monthly 1,600 hours = 10 FTE in each February week.",
      "Weekly volume files (a week column): a row goes to the week holding its date. With the usual Monday start a Sunday-dated row goes to the Monday six days before it; in a business area whose week starts on Sunday it is that week's first day. A row dated on a Monday always means the week the app lists under that Monday. If two rows fall in the same week the upload is refused, naming the rows, so nothing is dropped or doubled. The same goes for two rows in one month of a monthly file, and for weekly and monthly FTE demand files.",
      "Shrinkage and attrition keep their own page (Upload Shrinkage) because they convert raw WFM exports.",
      "Data uploaded for a business area is used only by that business area's plans. In an organisation-wide file every row needs a Business Area: rows of other business areas, rows without one and rows marked \"All\" are not used by any plan. A sub business area, channel or site left blank on a row applies to all plans of that business area."
    ]
  },
  {
    id: "data-quality",
    title: "Data-Quality Checks",
    body: "Every load is checked before it reaches the plans: a file you upload, rows another system pushes with an API key, and files a scheduled feed fetches. The checks never change your numbers; they either reject a load or flag it.",
    bullets: [
      "Blocking problems reject the whole load and nothing is saved. You get the row numbers and the reason: a required column is missing (e.g. no date column), a date, time or number cannot be read (e.g. a 'Total' row in the date column), a value is negative, the same period appears twice, or a date is more than 10 years back or 3 years ahead.",
      "Duplicates follow each file's real grain: weekly shrinkage and attrition files may have one row per site, team or other column for the same week and business area (shrinkage hours are added up). Rows that repeat on every column are a warning there, not a rejection.",
      "Messages refer to row numbers as in a spreadsheet (the header is row 1, the first data row is row 2) and to columns. They never quote cells of the headcount or shift-schedule files (employee ids, names), and quote at most a short, cleaned-up snippet of other files. Results of organisation-wide files are shown only to people who can read the business areas in the file (system administrators when it names none), and alerts and e-mails give counts only, e.g. '1 duplicate row'.",
      "Warnings save the data and flag it: missing periods (gaps), stale data (actuals older than 14 days, or a forecast that has already ended), values far from history, and totals that do not add up.",
      "Outliers: each period is compared with the median of the periods before it (the same weekday for daily data, the last 13 weeks for weekly data). Robust z = 0.6745 × (value − median) ÷ MAD, where MAD is the median distance from that median; above 3.5 is flagged. It is also flagged if it is more than 50% off the same week last year.",
      "Worked example: weekly FTE demand of 100, 102, 98, 101, 99, 100, 103, 97, then 130. Median = 100; the distances are 0, 2, 2, 1, 1, 0, 3, 3 so MAD = 1.5; robust z = 0.6745 × 30 ÷ 1.5 = 13.5, so week 9 gets a warning. A value of 104 gives 1.8 and passes.",
      "Totals: interval rows for a date must add up to that date's daily total row (within 1%), for volumes, and the plan uses the interval rows, never both. Productive FTE must equal total FTE × (1 − shrinkage %) when a file gives all three. Example: total 100, shrinkage 25%, productive 70 → expected 75, so it is flagged. A day, week or month total added to days that already have more detailed volume or billable rows saved is flagged too, because the plan keeps using the detailed rows; choose Replace to use the new file instead.",
      "All thresholds are in Settings › Data-quality checks and, like other settings, can be stricter for one business area, LOB or site.",
      "Where to see results: the preview when you choose a file, the message after saving, 'Data quality of recent loads' under Settings › Data uploads, the Operational Dashboard's Data freshness tab, and the alert bell (rejected = Action, warnings = Check). You only see datasets of your own business areas."
    ]
  },
  {
    id: "feeds",
    title: "Automatic Data Feeds (API keys and scheduled pulls)",
    body: "System administrators can let other systems (ACD, WFM, HR) load data without anyone uploading files. Find it under Admin › Feeds & API keys (user menu, top right). Nothing runs until an administrator sets it up.",
    bullets: [
      "API keys (push): create a key, tick the data it may load (e.g. Volume & AHT actuals, FTE demand) and the business areas (or * for all). The key is shown once — store it in the sending system. It can be revoked at any time; 'Last used' shows when it was last accepted.",
      "The other system sends POST /api/feeds/push/<kind> with the header X-API-Key, and a JSON body {\"scope\": {\"business_area\": \"Retail\", \"sub_business_area\": \"Cards\", \"channel\": \"Voice\"}, \"rows\": [...]} or a CSV/Excel file with the scope in the address.",
      "A key follows the same rules as a person: a key for Retail cannot load Mortgages data, and organisation-wide data (headcount, shift schedule, shrinkage, new-hire classes) needs a key for all business areas. Changes it makes are recorded under the key's name ('API key: …') in the audit trail.",
      "Scheduled feeds (pull): give an https:// address of a CSV, JSON or Excel file, what it loads and for which scope, how often (every N hours, or a cron expression such as 30 5 * * 1-5 = 05:30 UTC on weekdays), and how to sign in (none, bearer token, user name and password, or an API key header). SFTP is not supported.",
      "Column mapping: one line per column, e.g. 'Week Start = week' and 'Gross FTE = total_fte', when the source uses different names from our templates.",
      "Run now asks the background worker to fetch the file: it runs within a minute and its result appears in History. A fetch that has not finished after 2 minutes is stopped (the server was too slow). History lists every run: when, rows received and loaded, and the reasons for a rejection. Failed runs can be e-mailed to system administrators (My notifications).",
      "Passwords and tokens are encrypted and never shown again; leave the field blank when editing to keep the saved one.",
      "Pre-signed or SAS addresses: everything after the ? is stored encrypted and shown as 'sig=…'. When you edit the feed, leave a … as it is to keep the saved value, or type a new one.",
      "Feeds only reach public internet addresses: the address is checked when it is fetched and the connection goes to exactly the address that was checked.",
      "Run history is kept for 12 months. Data-quality results are too, and the newest result of each dataset always stays."
    ]
  },
  {
    id: "notifications",
    title: "E-mail and Teams Notifications",
    body: "Everything is off until you turn it on in Settings › My notifications (also in the user menu).",
    bullets: [
      "Events: a plan submitted for your approval (business-area admins), your plan approved, rejected or edited after approval (owner and submitter), alerts on plans you can see (shortfall, budget variance, hiring, data quality), and failed data feeds (system administrators).",
      "Choose e-mail and/or Teams per event. For Teams, create a Workflow 'Post to a chat when a webhook request is received' and paste its address; it is stored encrypted.",
      "As it happens, or a daily digest at the hour you choose, e.g. '2 plans awaiting your approval; Cards Voice short by 12 FTE from week 14'. Quiet hours hold messages until they end, in your time zone (UK, India or UTC).",
      "Messages only mention plans and data you can see. Colleagues are named only to people with planner rights in that business area; others see 'A colleague'. Each alert is sent once and again only if its numbers change.",
      "Your access is read from your work account each time you sign in. If you have not signed in for 30 days (your administrator can change this), messages stop until you sign in again. A system administrator can deactivate a person in Admin › People & access: their access, notification settings and waiting messages are removed at once and they cannot sign in until reactivated. Both actions are recorded in the audit trail.",
      "Send me a test queues a test message; My recent messages shows whether it was sent, is waiting (quiet hours or retry) or failed. If e-mail or Teams is unavailable the message is retried a few times; the action that caused it (e.g. approving a plan) is never affected. Messages are kept for 90 days."
    ]
  },
  {
    id: "staffing-calculator",
    title: "Staffing Calculator (Erlang C)",
    bullets: [
      "Builds an interval-level requirement for a call forecast (sample or CSV upload) using Erlang C with a service-level target, answer-time threshold and occupancy cap.",
      "Shows agents per interval, daily hours, weekly required FTE and the gap to current headcount; the quick calculator sizes a single interval.",
      "It is a what-if tool: nothing is saved."
    ]
  },
  {
    id: "cost-view",
    title: "Cost View: FTE in Money (New)",
    body:
      "Puts a price on the plan so finance can sign it off. Costs are only shown to planners and admins of the plan's business " +
      "area (viewers and recruiters never see them, and the database does not return cost settings to them). Until a loaded " +
      "cost per FTE applies to a plan its Cost rows are empty, and no FTE number on any plan changes.",
    bullets: [
      "Set up (Settings › Cost): loaded annual cost per FTE (salary + on-costs, full-time; part-timers count pro rata by weekly hours), overtime hourly rate or a premium over the base hourly rate (default ×1.5), the maximum overtime as % of contracted supply hours (default 10%), cost per hire (recruiting + onboarding, charged for everyone hired, including early drop-outs), agency cost per FTE-hour or per FTE-week, and the currency (e.g. UK sites GBP, India sites INR). Each save is a version effective from its date.",
      "Scopes, least to most specific: Organisation-wide → Site → Business area → Business area at a site. Organisation-wide and site figures, the reporting currency and the conversion rates (value of 1 unit in the reporting currency, e.g. 1 INR = 0.0095 GBP) are set by a system administrator; business-area figures by a planner in that business area.",
      "Rates: weekly cost per FTE = annual ÷ 52; daily = weekly ÷ working days per week, on each working day (closed holidays are paid, other days cost 0); base hourly = annual ÷ 52 ÷ the plan's FT weekly hours; overtime hourly = the overtime rate, or base hourly × premium; agency hourly = the hourly rate, or the weekly rate ÷ FT weekly hours.",
      "Cost rows (Operational Dashboard › Cost, per business area in the reporting currency; the plan page links there from under the Upper Summary): Supply Cost = FTE in production × daily cost, day by day; Overtime Cost = overtime hours × overtime rate; Hiring Cost = people hired × cost per hire on the day their class starts (early drop-outs included, once hiring results are recorded) + trainees and nesting agents × daily cost (drop-outs are not paid); Total Cost = Supply + Overtime + Hiring; Cost of FTE Gap = the week's shortfall FTE × daily cost, on every working day of the week (the shortfall is netted within each week, so a month is the sum of its weeks); Budgeted Cost = budgeted FTE × daily cost × days (where a budget exists); Actual Cost = actual FTE × daily cost × days; Actual vs Budget Cost = Actual − Budgeted. Because rows are summed day by day, the days of a week add up to the week and the weeks to the month.",
      "Worked example (one week, UK site): 10 agents in production, loaded cost £36,400 a year → £700 a week, £140 a working day (5 days), £17.50 an hour on 40 h. Supply Cost = 10 × £700 = £7,000. 80 overtime hours at ×1.5 = 80 × £26.25 = £2,100. A class of 2 starts training: 2 × £1,000 cost per hire + 2 × 5 days × £140 trainee pay = £3,400. Total = £12,500. Required 20 FTE vs supply 12 → Cost of FTE Gap = 8 × £700 = £5,600 (8 × £140 on each of the 5 working days at day grain). With hiring results of 20 joined and 5 early drop-outs, the cost per hire is 20 × £1,000 = £20,000 while trainee pay counts the 15 who stayed.",
      "Close the gap (link under the plan's Upper Summary, next to the Cost link): the cost of covering the plan's shortfall from this week on, four ways, side by side: (a) hiring, using the hiring solver's classes (starters sized for throughput, so the cost per hire and training pay are for everyone who starts), so weeks nearer than training + nesting cannot be covered and new hires stay on the payroll to the end of the plan; (b) overtime, capped so that overtime already planned plus the extra stays within the maximum overtime % of contracted (non-overtime) supply hours each week (e.g. 10 FTE × 40 h = 400 h, 10% = 40 h; with 25 h already planned only 15 h more); (c) agency, from its lead time; (d) a blend that hires only when that is cheaper per FTE-week than the cheapest stop-gap, then fills each week with the cheaper of overtime (to its cap) and agency. Each option shows its cost (and in the reporting currency), FTE-weeks covered, and weeks not fully covered in time. It is analysis only: nothing is saved and a submitted or approved plan stays as it is. Agency appears only when an agency rate is set in Settings › Cost: an operation that uses no third-party staff (captive) leaves the agency rate blank, and agency is then left out of close-the-gap, its cheapest mix and the business-area optimiser.",
      "Worked example: 12 FTE short for 8 weeks (weeks 9–16 of a 16-week plan, 100 FTE supply), £30,000 a year (£576.92 a week), 37.5 h week (£15.38 an hour), overtime ×1.5 = £23.08/h capped at 10%, agency £24/h, cost per hire £2,500, 4 weeks training + 2 nesting. (a) Hire 12: 12 × £2,500 = £30,000 + training and nesting pay 12 × £576.92 × 6 = £41,538 + pay in production 12 × £576.92 × 8 = £55,385 → £126,923 for 96 FTE-weeks (£1,322 per FTE-week). (b) Overtime: 12 × 37.5 = 450 h needed a week but only 10% × 100 × 37.5 = 375 h allowed → 3,000 h × £23.08 = £69,231, covering 80 FTE-weeks; 2 FTE stay uncovered in all 8 weeks. (c) Agency: 3,600 h × £24 = £86,400 for all 96 FTE-weeks. (d) Blend: hiring costs more per FTE-week than overtime (£865), so overtime to its cap (£69,231) + agency for the other 2 FTE (2 × 37.5 h × 8 × £24 = £14,400) = £83,631 for all 96 FTE-weeks. If the gap lasted to the end of a long plan, hiring would win, because pay is cheaper than overtime or agency once the one-off cost is spread.",
      "Scenarios and compare: Compare scenarios adds Total cost and Cost of the FTE gap per scenario with the difference from the baseline; Compare plans adds both plans' total cost in the reporting currency and the difference. Business-area roll-ups show the Cost rows summed in the reporting currency (a plan without a conversion rate is listed as not included). The Excel export adds a COST sheet for planners and admins only."
    ]
  },
  {
    id: "sl-supply",
    title: "Projected Service Level and Capacity",
    body:
      "Staffing to target in reverse: instead of 'how many people do we need for 80/20?', 'what service level and speed of answer " +
      "does the supply we have give?'. Shown on Volume Based Voice and Chat plans, and Outbound plans on the Erlang dialler model, " +
      "at day, week and month grain.",
    bullets: [
      "Rows: Projected Service Level (%), Projected ASA (s) and Projected SL Gap vs Target (pts) = SL − target. There is one service-level row: the Home page Service Level card, roll-ups and exports read this same number. They also appear in the summary chart's hover read-out.",
      "Method: productive agent-hours per week = (projected supply FTE × FT weekly hours + overtime hours) × (1 − shrinkage), the same hours as the Projected Supply HC row. They are scheduled to the forecast's shape: each day gets a share in proportion to its required hours and, with interval demand, each interval in proportion to its required agents. Erlang C then gives each interval's (or, for daily/weekly/monthly volume, each day's) SL and ASA; periods are contact-weighted averages. With interval data the open hours come from the intervals that have demand; Settings › open hours per day is only used for daily, weekly or monthly volume.",
      "Worked example: 384 calls on a Monday, AHT 300 s, 8 open hours of 60-minute intervals → 48 calls an hour = 4 Erlangs. Supply 1.25 FTE × 40 h × (1 − 20% shrinkage) = 40 productive hours → 5 agents an hour. Erlang C: P(wait) = 0.554, SL(20 s) = 1 − 0.554 × e^(−(5 − 4) × 20 / 300) = 48.2%, ASA = 0.554 × 300 ÷ (5 − 4) = 166 s; gap to an 80% target = −31.8 points.",
      "Chat uses AHT ÷ concurrency; Outbound on the Erlang dialler model uses connected calls and its abandon target (answered within 2 seconds). Outbound on the linear model has no inbound service level (blank), and neither does a multi-channel (Blended) plan. A fraction of an agent counts in proportion: 30.4 agents in an interval is 30 agents all interval plus one for 40 % of it, so the service level, ASA and abandon rate are interpolated between 30 and 31 agents (it used to drop the fraction, so the service level moved in steps and ignored up to one agent per interval). ASA is blank when the supply is below the workload in some interval (the queue would never clear).",
      "Projected Handling Capacity uses the same work content and utilisation as the requirement: Voice = available productive hours × occupancy cap × 3600 ÷ AHT; Chat = … × chat utilisation × 3600 ÷ (AHT ÷ concurrency); Outbound = … × outbound utilisation × 3600 ÷ (connect rate × AHT + (1 − connect rate) × seconds per unconnected attempt), in dial attempts. Example (chat): 16.28 FTE × 40 h × (1 − 20%) × 0.8 × 3600 ÷ (600 s ÷ 2) = 5,000 chats, exactly the forecast the 16.28 FTE were sized for. Blended plans mix calls and items, so their capacity is blank. A completed week uses its actual shrinkage and AHT where they were uploaded.",
      "Back Office reports its service level as % of items worked within the TAT at projected supply (Projected Service Level), and its capacity from the backlog queue, so no ASA rows are added there."
    ]
  },
  {
    id: "erlang-a",
    title: "Erlang A: Staffing with Customer Abandonment (New)",
    body:
      "Erlang C assumes every caller waits as long as it takes. Real callers hang up, and every caller who hangs up shortens the queue " +
      "for the ones behind them, so Erlang C over-staffs a queue where people abandon. Erlang A adds one number, the customers' mean " +
      "patience, and gives the service level, speed of answer and the share of callers who hang up. It is off by default: every plan " +
      "keeps its numbers until someone picks Erlang A for Voice or Chat.",
    bullets: [
      "Where: Settings › Channel parameters › Voice (or Chat) › Queue model: Erlang C (default) or Erlang A (with abandonment). Then set Mean customer patience (seconds) and, optionally, Max abandon %. Like every setting these are saved for the chosen scope (global, location or business area › sub area › channel › site) from the effective week on, so you can switch a team over from a given week. Voice and Chat have their own settings.",
      "Patience = average time a caller is willing to wait before hanging up. Your ACD does not report it directly; estimate it as average abandon time ÷ abandon rate (e.g. callers who hang up wait 30 s on average and 25% of callers hang up → 30 ÷ 0.25 = 120 s), or from historic data. For chat it is the time a customer waits for a chat to be picked up before leaving.",
      "Requirement (interval volume): the smallest number of agents that meets the service-level target AND, if set, the max abandon %, within the occupancy cap. Service level = calls answered within the threshold ÷ calls offered (callers who hang up count as not answered). ASA is the average wait of answered calls. Occupancy counts answered calls only. Chat uses AHT ÷ concurrency exactly as Erlang C does; patience stays in real seconds.",
      "Plan rows when Erlang A is on: Projected Service Level and Projected ASA (s) now come from Erlang A; Projected Abandon % = share of contacts that would hang up at the projected supply; Abandon % at Required = the same at the required staffing. Interval → day → week → month roll-ups are contact-weighted averages, exactly like the service level. The plan shows a note saying Erlang A is on, with the patience and the week it applies from. The interval view adds Abandon % at Required, and with a shift schedule also Projected Abandon %. A plan with several channels keeps each channel's own queue in the interval view: its SL rows combine the channels' service levels weighted by their contacts, and abandon rows are per Erlang A channel (e.g. Abandon % at Required — Voice).",
      "Worked example: 100 calls a half hour, AHT 300 s → 100 × 300 ÷ 1800 = 16.7 Erlangs, target 80% in 20 s. Erlang C needs 21 agents (SL 82.6%). With a mean patience of 120 s, Erlang A needs 19 agents: SL 83.2%, ASA 6 s, 6.0% of callers hang up (18 agents would give only 77.7%). The 21 Erlang C agents would actually give 91.4% with 3.0% abandoning. Add a 3% abandon ceiling and Erlang A asks for 21 agents (20 agents lose 4.3%).",
      "As patience grows Erlang A turns into Erlang C (with very long patience the numbers match to the decimal). Usually Erlang A needs fewer agents than Erlang C, because callers who hang up shorten the queue. But it can need MORE when patience is short compared with the SL threshold: callers who hang up before the threshold count as not answered. Example: 100 calls a half hour, AHT 120 s, 95% in 60 s, patience 5 s: Erlang C needs 10 agents, Erlang A 11 (at 10 agents only 94.2% are answered within 60 s). An abandon ceiling can also raise it. Daily, weekly or monthly volume is spread evenly over the open hours (Settings: open hours per day) and sized with the same queue model per interval, so the requirement and the Projected Service Level agree: 300 calls a day at 300 s and 80/20 need 8.3 FTE, where workload ÷ 85 % occupancy gave 4.9 FTE and only about 30 % service level. Even arrivals are a lower bound (they ignore intraday peaks): upload interval volume for the most accurate requirement. Settings › Channel parameters › Daily, weekly or monthly volume can switch a scope back to workload ÷ occupancy for long-range capacity.",
      "Outbound is not affected: its Erlang dialler model already treats a connected call not answered within 2 seconds as abandoned by the dialler (a nuisance call), so the abandon rate there is a dialler target, not customer patience. Back Office is not a phone queue and keeps its own models."
    ]
  },
  {
    id: "capacity-overview",
    title: "Capacity Planning Overview",
    body: "Planning Workspace manages plans across business areas and tracks history.",
    bullets: [
      "Create or duplicate plans, then open Plan Detail.",
      "Workspace layout: pick a business area on the left (the count is its plans; a red dot means a plan of record is short of FTE in any of the next 4 weeks, or a plan is awaiting approval: a surplus in a later week does not cancel a short week). The header cards show active plans by channel, sites, the FTE gap (each plan's average over the next 4 weeks, added up over the plans of record: Save-As alternatives are other versions of the same scope and are not counted; on the History tab nothing is totalled), and plans awaiting approval. Each plan card shows that average and, when any of those weeks is short, how many and the worst (e.g. -8, -8, +9, +9 shows Gap +0.5 · 2 wk short, worst -8.0); the Short filter uses the weeks, not the average. The Risk Band averages the current and future weeks only.",
      "Board view: one column per sub business area, plans grouped once by channel (a multi-channel plan shows as e.g. 'Voice + Chat'). Each card shows site, plan type, approval status, timeline (week X of Y), owner, last update and the next-4-week FTE gap. The gap is the plan's current calculation: when its data, settings or inputs changed since it was last calculated, the card shows 'updating' and is brought up to date in the background: recalculated if its own inputs changed, otherwise just marked current, so the label clears either way (Home and the plan page always recalculate when needed). A viewer's card says when it was calculated instead. History plans are locked and never updated; 'Not calculated' means the plan has not been calculated yet.",
      "Use '+' on a column (or '+ Create a plan here') to start a plan with that sub business area filled in. Filter by type, by 'Short of FTE' or 'Pending approval', or type in Find a plan; switch to List for a table view, and Export list downloads the visible plans as CSV.",
      "Plan Detail includes weekly tables, notes, and validation views.",
      "Hiring Plan Solver (Plan Detail options): recommends new-hire class start weeks and sizes to close the projected FTE shortfall, accounting for the training + nesting lead time (and optional weekly attrition erosion). Weeks that can't be covered in time are flagged; 'Apply as classes' writes the recommendation into the plan's new-hire classes for review.",
      "Risk-Based Staffing (Plan Detail options): required FTE if you staffed to a higher percentile of demand (P50/P75/P90). The demand band comes from the Demand CV you type (a coefficient of variation, as a fraction) or 10% when blank; each percentile re-runs the capacity engine with volume at that percentile of the same lognormal demand model Monte Carlo uses (P50 is the plan; at CV 10%, P90 is 1.14 × forecast volume).",
      "Monte Carlo (Plan Detail options): simulates uncertain demand (one lognormal demand multiplier per draw, median 1, spread = Demand CV or 10%, the Risk Band's model) applied to every current and future week; reports P(every week covered) = share of draws in which the requirement at that demand (scaled for proportional plans, recalculated for queue-sized plans) ≤ supply in all weeks, the per-week coverage, the expected number of short weeks, and the peak week's required FTE (P50/P90/P95). Past weeks are not simulated.",
      "Segment (Plan Detail options): an optional free-text dimension on a plan (e.g. tenure, language, LOB, customer tier). Set it on the plan, then filter the Planning list by segment. It is a tag for organising plans and does not affect any calculation.",
      "Custom dimensions (Settings › Plan dimensions): define your own ordered dimensions (e.g. tenure band, language) with optional allowed-value lists. Each plan can then be tagged with values for those dimensions (Plan Detail → Dimensions), and the Planning list can filter by any dimension and value. Like Segment, dimensions organise plans and do not affect any calculation or rollup.",
      "Demand by Dimension (Plan Detail options and BA rollup view): an opt-in view that re-buckets the per-scope FTE balance (required / supply / shortfall / coverage) by a custom dimension. Tag scopes with dimension values in Settings › Plan dimensions › Scope tags, or through the scope-dimensions endpoint; the grouping only re-aggregates already-computed numbers, so it never changes a staffing figure, and the default BA/SBA/Channel/Site rollup is untouched.",
      "Approval workflow (Plan Detail options): a plan moves Draft → Submitted → Approved or Rejected (with Reopen back to Draft). Any edit to a submitted or approved plan (plan details, grid values, roster, new-hire classes, extend) sends it back to Draft and records \"edited after approval → draft\" with who made the edit; recalculating, notes, saved scenarios and your own what-if do not. Each transition is attributed (who + when + optional note) and logged to the activity feed as an audit trail. Only admins for the plan's business area can approve or reject, and never a plan they submitted themselves.",
      "Top-Down Allocation (Plan Detail options): spread an org/BA-level target (a hiring number, an FTE cap) down to the child scopes by a chosen basis — proportional to required FTE, shortfall, supply, or an equal split. Whole-number allocations use largest-remainder rounding so the integer parts sum exactly to the target. The split counts the current week and later only: a team that was short only in weeks already gone gets no share.",
      "Cross-Skill Optimiser (Plan Detail options): the weekly greedy borrow/lend matching (largest shortfall first; only donors the cost optimiser would allow: same channel and site, or a shared Cross-skill group; then the same business area and the largest spare), summarised with within-BA % / within-channel %, peak weekly lend and the residual shortfall.",
      "BA rollups provide summarized capacity views."
    ]
  },
  {
    id: "advanced-features",
    title: "Advanced Capacity Features (Recent)",
    body: "Recent additions to the planning suite. All of these are additive and opt-in — they never change the default capacity numbers unless you explicitly use them, and none of them alter the core Erlang/coverage calculations.",
    bullets: [
      "Scope balance and Top-Down Allocation by shortfall use each team's weekly shortfall (average of max(required − supply, 0) over the weeks, and its peak), so a team short in its busy weeks gets a share even when its quiet weeks average the gap away.",
      "Flexible dimensions — registry: define your own ordered, custom dimensions (e.g. tenure band, language, line-of-business, customer tier) with optional allowed-value lists, in Settings › Plan dimensions. Custom dimensions are stored alongside the fixed Business Area / Sub-BA / Channel / Site hierarchy and need no data migration.",
      "Flexible dimensions — tag & filter plans: tag each plan with values for the registered dimensions (Plan Detail → Dimensions), then filter the Planning list by any dimension and value. The legacy single 'Segment' tag is preserved as one of these dimensions.",
      "Flexible dimensions — dimensioned demand: tag demand scopes with dimension values in Settings › Plan dimensions › Scope tags, or through the scope-dimensions endpoint. Tagging is a non-destructive sidecar — it does not rewrite the timeseries scope key.",
      "Flexible dimensions — Demand by Dimension: an opt-in view (Plan Detail and the BA rollup view) that re-buckets the per-scope FTE balance — required, supply, shortfall and coverage — by a chosen custom dimension. It only re-aggregates numbers the engine already computed, so it can never change a staffing figure, and the default BA/SBA/Channel/Site rollup is untouched.",
    ]
  },
  {
    id: "calculations",
    title: "Calculations Reference",
    body: "Every staffing number in CAP CONNECT comes from the formulas below. Intervals are 30 minutes unless your rows or Settings › Interval minutes say otherwise (5, 10, 15, 30 or 60), and the basis is kept consistent across grains. Occupancy is honoured for both Voice and Back Office.",
    bullets: [
      "Voice (Erlang C): offered load A = calls × AHT ÷ interval_seconds (erlangs). Required agents are the smallest N meeting the Service Level target (X% answered in T seconds) AND the occupancy cap (busy time ÷ staffed time ≤ cap). Outputs per interval: agents, SL, occupancy, ASA, and PHC (calls a staffed line can handle).",
      "Chat (Erlang with concurrency): effective AHT = AHT ÷ concurrency (an agent handles ~N chats at once), then the same Erlang C solve. Required FTE, SL and PHC are all Erlang-based.",
      "Outbound (Settings › Channel parameters › Outbound). The uploaded volume is dial attempts (a 'dials' or 'attempts' column also works). Connected calls = attempts × connect rate (Settings, or a connect_rate column per row). Connected calls take the AHT (talk + wrap); each unconnected dial takes the 'agent seconds per unconnected dial' (0 for a predictive dialler).",
      "Outbound — Linear model (default): productive hours = (connected × AHT + unconnected × dial seconds) ÷ 3600 ÷ utilisation; FTE = hours ÷ (1 − shrinkage) ÷ paid hours. Example: 10,000 dials, 40% connect, AHT 300 s, 20 s per unconnected dial, utilisation 80%, shrinkage 30%: (4,000 × 300 + 6,000 × 20) ÷ 3600 = 366.7 h ÷ 0.8 = 458.3 h ÷ 0.7 = 654.8 paid h ÷ 40 = 16.4 FTE for the week. With connect rate 100% and no dial time this is the same as before these controls existed.",
      "Outbound — Erlang model (predictive dialler): each day's connected calls arrive evenly over the dialling hours. Per interval, Erlang C finds the fewest agents so that no more than the 'max abandoned (nuisance) calls %' of connects wait over 2 seconds for an agent, within the utilisation cap. Hours = agents × dialling hours (+ dial time of unconnected attempts). Example: 1,600 dials, 50% connect, AHT 180 s, 8 dialling hours, 30-minute intervals: 50 connects an interval = 5 Erlangs; 3% max abandon needs 11 agents → 88 productive hours. Interval uploads are solved per interval the same way.",
      "Back Office — Linear model (default): productive hours = items × SUT ÷ 3600 ÷ utilisation, all on the day the items arrive; FTE = hours ÷ (1 − shrinkage) ÷ paid hours. Example: 1,000 items × 360 s = 100 h ÷ 0.9 = 111.1 h ÷ 0.7 = 158.7 paid h = 3.97 FTE for a 40-hour week.",
      "Back Office — TAT model: items only have to be worked within the TAT (working days), so each day's workload is spread evenly over its TAT window (the arrival day and the next TAT − 1 working days). No item is older than the TAT when worked, and peaks are smoothed. Example (TAT 5): 1,000 items arriving on a Friday (158.7 paid h) need 158.7 ÷ 5 = 31.7 h on each of Fri, Mon, Tue, Wed, Thu, so 0.79 FTE in that week and 3.17 FTE the next. A steady flow needs the same FTE as the linear model. Days before the plan start use the uploaded volume; if there is none and no opening backlog is set, they are assumed to run like the same weekday of the plan's first week (so a Monday peak is not copied onto every earlier day). The TAT is 1 to 60 working days.",
      "Back Office — Erlang model: items arrive evenly over the operating hours of each day; per interval, Erlang C finds the fewest agents meeting the Service level % (items started within the TAT) and the utilisation cap. Hours = agents × operating hours. Example: 160 items, SUT 600 s, 8 hours, 30-minute intervals: 10 items an interval = 3.33 Erlangs → 4 agents (85% cap) → 32 productive hours (linear: 31.4 h). Use it for small teams where whole-agent staffing matters.",
      "Back Office opening backlog (Settings): items already waiting when the plan starts are added to the requirement, spread over the first TAT window. Example: 900 items × 360 s ÷ 0.9 = 100 productive h over Mon–Wed with TAT 3.",
      "Back Office service level and capacity: Projected Handling Capacity = items the projected supply can work = supply FTE × paid hours × (1 − shrinkage) × utilisation × 3600 ÷ SUT on working days; a completed week uses its actual shrinkage and SUT. Projected Service Level = % of the items worked in the period that were worked within the TAT (oldest first).",
      "Interval → Daily rollup (true SUMPRODUCT): daily FTE = Σ(staff-seconds across the day) ÷ ((plan FT weekly hours ÷ working days) × 3600 × (1 − shrink)). staff-seconds = agents × interval_seconds. This is the only roll-up method for the daily grain.",
      "Daily → Weekly / Monthly rollup: required FTE is a LEVEL, so the week's FTE is its hours divided by the week's available hours, i.e. the average of the daily levels over the working days (not a sum, and not weighted by volume: 1,000 calls on Monday and 100 on each other day give day FTE 21.43 and 5.36 × 4, and a week of 8.57). PHC sums (throughput); Service Level is volume-weighted.",
      "Operating days: weekly/monthly conversions use the Business-Area operating days from Settings (e.g. bo_workdays_per_week); a plan month is weekly hours ÷ working days per week × the month's working days, e.g. 40 ÷ 5 × 23 = 184 hours in March 2027. (Only the tenure bands count a month as 52 ÷ 12 ≈ 4.333 weeks.)",
      "Shrinkage: the two parts add up, as in a spreadsheet: 15% out of office + 5% in office = 20% overall. A Back Office file with time-to-work hours measures the in-office part on the hours left after absence: 5 of the 85 hours left is 5.88%, and 15% + 5.88% × 85% = 20%. A file with only an overall % is used as it is; when it has both parts, they decide. Productive fraction = 1 − overall_shrink; all values are clamped to 0–100%.",
      "Attrition: annualized = (weekly leavers ÷ average active FTE) × 52, scoped to the plan's Business Area → Sub Business Area → Modality (Voice/Back Office/etc.) → Site. In a leaver file each leaver counts as the FTE in their row: 0 counts as nothing, and a blank counts as 1.",
      "Projected attrition (Upload Shrinkage → Attrition): the weekly attrition rate can be projected forward (Holt level + trend) with a P10/P90 band, so you can see whether attrition is trending up or down and feed a forward view into planning.",
      "Learning curve (new hires): during Nesting and SDA, agents are partially productive (productivity %) and may handle slower (AHT uplift). Effective agents = headcount × productivity ÷ (1 + uplift). Nesting precedes production; SDA agents are already in supply, so only their shortfall vs a full head is applied.",
      "Backlog (Back Office volume plans): projected day by day as closing backlog = opening backlog + arrivals − items worked, where items worked = the smaller of the queue and the supply's capacity (above), oldest first. Arrivals are actual items on past days with actuals, otherwise forecast items (with the volume what-if). A 'backlog' column in the actual upload resets the projection to that measured value. The Backlog (Items) row shows the backlog at the end of each period, so day, week and month agree. Example: 10 FTE can work 504 items a day; 600 a day arrive, so the backlog grows by 96 a day to 480 by Friday.",
      "Queue rows (Planning › Lower Grid: Include 'Queue (Items)'): Queue (Items) = backlog at the start of the period + arrivals; Projected Items Worked (#) = items the supply works. 'FTE Required @ Queue' (Upper Grid: Include) = the requirement plus the carried backlog: at each week start, the backlog beyond what the capacity model leaves for later on purpose (e.g. within the TAT window) is added as extra work for that week. Example: 480 items carried × 360 s ÷ 0.9 ÷ 0.7 ÷ 40 = +1.9 FTE.",
      "What-if 'Apply backlog to next week' (Back Office): puts that carried backlog into the main requirement (FTE Required @ Forecast Volume and the Over/Under rows) from the current week on. Off by default.",
      "What-if dials: volume and AHT deltas are multiplicative (× (1 + delta/100)); shrink delta is additive percentage points (30% + 5 → 35%). Dials apply only to the active/future window, never to past/locked periods.",
      "Saved scenarios: the current What-If dials can be saved as a named, reusable case (e.g. Base, Downside, Peak season). Apply re-loads a scenario's dials as your personal What-If and recomputes your view; Compare computes a baseline (no dials) plus each saved scenario side by side (weekly-average of each upper-summary metric) without disturbing the live plan.",
      "FTE Over/Under = Projected Supply − Required @ scenario (positive = surplus, negative = shortfall). Reported vs MTP (Forecast), Actual, Tactical and Budgeted requirements.",
      "FTE Over/Under vs Actual: a completed week is worked out from its actual volume, AHT and shrinkage; the week in progress and later weeks have no figure there. Example: 2,560 items at 400 s and 80% utilisation in a 40-hour week are 8.89 productive FTE; with 20% actual shrinkage that is 8.89 ÷ 0.8 = 11.11 FTE required, so 10 people are 1.11 short, although the plan asked for 10. A figure that was not uploaded is taken from the plan and marked * (planned used). When only some days of a past week were uploaded, the other days the plan has work on are taken as planned and the week is marked the same way; a day uploaded as 0 counts as 0. A month in progress takes its completed weeks on actuals and the rest as planned. The forecast rows of past weeks stay as they were. The Home card shows the week in progress as planned; its reasons compare the last two completed weeks on actual volume, AHT, shrinkage and attrition.",
      "Actual rows (Actual Volume, Actual Attrition HC, Actual New Hire HC, shrinkage hours) are blank in weeks still ahead, and Actual Volume and shrinkage hours also in past weeks with nothing uploaded. 0 means a real 0: an uploaded 0, or a past week without leavers.",
      "Tactical Forecast: from the tactical upload, or typed for a week in Forecast & Workload (a typed week replaces the upload for that week). A typed volume is sized exactly as the same volume uploaded would be: it takes the week's forecast shape (its intervals, else its days), with the forecast's AHT, and each interval or day is sized afresh with the plan's model (Erlang for Voice and Chat, so 8,000 typed calls need more than 5,000 but less than 8,000 ÷ 5,000 times as many FTE: queues are not linear); the Volume what-if dial moves it like any tactical volume. A week without forecast volume is spread over the working days like a weekly upload, at the default AHT. FTE Over/Under vs Tactical = supply − that requirement.",
      "Budgets of a Blended (multi-channel) plan are the sum of its channels' budgets for the week (Voice 40 + Back Office 20 = 60 Budgeted HC); within a week or month the budget is averaged over the working days that have one. A level typed for one week (Budgeted HC/FTE, SME HC, TL/Agent ratio, Seats) counts for that week's days only: in the month view, 3 weeks at 100 and one typed week at 120 show 105, not 120, and the month's Budgeted Cost is the sum of its weeks.",
      "Budget vs Actual (BvA): Budgeted FTE is the budget headcount from the budget upload (or a typed value; it does not move with what-if dials), while FTE Over/Under vs Budgeted on a volume plan compares supply with the requirement at the budget volume and AHT (the budget volume is sized exactly as an upload of it would be: the week's forecast shape — its intervals, else its days — is scaled to the budget and each interval or day is sized afresh with the plan's model, Erlang for Voice, Chat and the Back Office Erlang model, so the same budget needs the same FTE whatever the forecast is; a week with no forecast is spread over the working days like a weekly upload and sized the same way; a budget week with no volume uses the forecast volume at the budget AHT; the Back Office TAT/backlog model scales its workload to the budget; when a week has no budget requirement at all, Budgeted FTE is used); the budget alert compares projected supply with Budgeted FTE; Actual FTE is the roster headcount: agents in production on the plan's Employee Roster (part-timers FTE-weighted), the same figure as Actual Agent HC; Variance = Actual − Budgeted.",
      "Supply projection: future supply = prior supply − attrition + new-hire additions, floored at zero, applied forward in time; learning-curve ramp reduces the effective (capacity) supply, not the displayed headcount."
    ]
  },
  {
    id: "data-flow",
    title: "Data Flow (Uploads → Pages)",
    body: "Which upload feeds which calculation and page. Uploads are normalized and stored per scope (Business Area → Sub BA → Channel → Site), then read by the plan engine and dashboards.",
    bullets: [
      "Headcount upload → the business area, team, channel, location and site choices.",
      "Voice forecast/actual/tactical (volume + AHT by date/interval) → Voice Erlang calcs → Plan Detail (interval/day/week/month), Ops, and the Capacity rollup.",
      "Back Office forecast/actual/tactical (items + SUT by date) → BO linear/Erlang calcs → Plan Detail, Ops, BvA, Capacity rollup.",
      "Chat & Outbound forecast/actual (items/contacts + AHT) → Chat/OB Erlang calcs → Plan Detail and Capacity rollup.",
      "Shift schedule → scheduled against required agents in the interval view, and business areas of leavers. It is not supply: that comes from the plan's Employee Roster and new-hire classes.",
      "New Hire classes (training/nesting/production starts, grads, employee type) → learning-curve ramp & supply additions.",
      "Shrinkage & Attrition raw uploads → normalized weekly series → plan shrinkage/attrition, KPIs.",
      "Budget upload → Budgeted FTE/AHT → BvA tables and the Budgeted Over/Under.",
      "Settings (effective-dated) → SL targets, occupancy caps, shrinkage, operating days, capacity model, concurrency → every calculation above.",
      "Home page: KPI cards (Staffing Gap, Hiring, Shrinkage, Attrition, Service Level, Handling Capacity) and their embedded trend lines read one plan's upper summary table (Required, Supply, Over/Under, SL, PHC): pick the plan under 'Cards show' (remembered on this device); by default your first plan with numbers, plans of record first. Each card shows the latest week on or before today and its change from the week before; a plan that has not started shows its first week with no change. The chip on each card says whether the plan meets its target that week: Staffing Gap is Met at zero or above and Risk when short; Hiring Need is Risk when there is any; Service Level is Risk below its target; Shrinkage and Attrition are Risk above the planned figure; Hiring, Handling Capacity and Productive FTE Required show Watch (no target). The small label next to it is the change from the week before. The Active Plans list names each plan with its business area, channel, site and status. The 'Top Drivers of Staffing Gap' insight ranks what is moving the gap (see Calculations) from the same plan data.",
      "Ops Dashboard: requirements-vs-supply, Voice and Back Office metrics, and trends are derived from the same per-plan calculations aggregated across the selected scope — no separate data source.",
      "BA rollup: child plan upper tables are summed/averaged (Over/Under and required by scenario) to a Business-Area capacity view."
    ]
  },
  {
    id: "scheduling-staffing",
    title: "Scheduling and Staffing",
    bullets: [
      "Shift schedule: download the template, upload the file and preview it in Settings › Data uploads.",
      "Hiring Cadence page: HR records results per class; classes are managed in the plan.",
      "The plan's Employee Roster and new-hire classes feed supply."
    ]
  },
  {
    id: "dataset-ops",
    title: "Dataset and Ops Views",
    bullets: [
      "Dataset page: one row per plan and day, 100 to a page; Download all rows gives the whole list. Series: Forecast is the plan's own figures; Actual is the completed weeks as they really went; Auto uses actuals for completed weeks and the forecast for the rest. planned_used names a figure that had no actual, where the planned one is used.",
      "Operational Dashboard: required FTE against supply, attrition and shrinkage, budget against actual, hiring, cost and data freshness for every plan the filters choose.",
      "Voice and chat are planned on volume and AHT, back office on items and SUT."
    ]
  },
  {
    id: "budget-shrink",
    title: "Budget and Shrink",
    bullets: [
      "Shrink and attrition uploads are normalized to weekly series.",
      "Budgets (weekly budgeted headcount and AHT/SUT per business area, sub business area, channel and site) are uploaded in Settings › Data uploads › Budget, with the data-quality check; the old Budget page now opens there. They feed FTE Over/Under vs Budgeted, Budget vs Actual on the Operational Dashboard and the budget variance alert."
    ]
  },
  {
    id: "settings-effective",
    title: "Settings and Effective-Dated Config",
    body: "Settings store an Effective Week (Monday). Computations use the latest settings where effective_week <= target date.",
    bullets: [
      "Save today -> applies to this and future weeks.",
      "Change next week -> applies from next week onward; past weeks keep older settings."
    ]
  },
  {
    id: "uploads-storage",
    title: "Uploads and Storage",
    bullets: [
      "Headcount: provides the business area, team, channel, location and site choices. Replace keeps only the people in the file, so send everyone; Append changes or adds the people in the file.",
      "Roster: WIDE/LONG; stored as roster_wide and roster_long (dedupe by BRID,date).",
      "Forecasts/Actuals: Voice (volume + AHT by date/interval), BO (items + SUT by date).",
      "Shrinkage and Attrition: raw -> weekly series for KPIs."
    ]
  },
  {
    id: "templates-normalizers",
    title: "Templates and Normalizers",
    bullets: [
      "Headcount: BRID, Full Name, Line Manager BRID/Name, Journey, Level 3, Location, Group.",
      "Voice/BO: Date (+ Interval for Voice), Volume/Items, AHT/SUT.",
      "Shrinkage/Attrition: Raw -> normalized + weekly series."
    ]
  },
  {
    id: "roles-permissions",
    title: "Roles and Permissions",
    bullets: [
      "A plan you cannot change (you are a viewer or recruiter there, or a planner of another business area) opens read-only: the grids (roster cells included), Save, Save as, Extend, Delete Plan, the roster and new-hire tools and notes are switched off, with a note saying who can change it; what-if dials, saved scenarios, drift against baselines, comparisons, Training Details and exports still work. A History plan is frozen for everyone: no edits, what-ifs, approval steps or hiring results (record them on the current plan). New plan in the Planning Workspace needs planner rights in the business area.",
      "Viewer: read plans, dashboards and reference data of the business areas granted, plus organisation-wide data (global settings, holidays, shrinkage) that plans need; use the Staffing Calculator. In rosters, the shift schedule and the headcount file, viewers and recruiters see only the columns the calculation uses (role, FT/PT status and hours, work status, class, business area and hierarchy, site and location, hire / training / nesting / production / leave / termination dates, weekly hours, FTE, skills, language, shift and schedule dates). Every other column is hidden, on screen, in Excel, CSV and PDF exports and in change history: names, employee IDs, managers, and any extra column of an HR or WFM file (payroll ID, national ID, agent login, gender ...). Every row of an organisation-wide shift schedule, headcount, new-hire, shrinkage or attrition file must name its business area: a blank cell, \"All\" or \"*\" is refused at upload with the rows listed (a file uploaded for one business area takes it from the upload). Tenant administrators see any older rows without one under Settings › Data uploads.",
      "Columns visible to viewers (Admin › People & access, system administrators): add a column such as Team or Tenure band to show it to viewers and recruiters as well. Columns with personal details cannot be added: names, managers or team leads, contact details and dates of birth; any identifier of a person or their accounts (employee, staff, badge, payroll or personnel number, HR reference, login or user id, national insurance or other national id, passport), however it is written: one-word HR-system headers such as EMPLID, PERNR or BADGEID are refused too, and spaces, dots and capitals make no difference; ids of things, such as Queue ID, Team ID or Desk No, can be added; and pay or special-category data (salary, bank details, gender, age, ethnicity, religion, health, disability). Contact, line, account and lead words are refused in any order, with brackets or as a plural (\"Contact (Home)\", \"Line - Work\", \"Contact(s)\", \"Lead (Team)\"), except in a work phrase such as Contact Type, Contact Centre, Line of Business, Service Line, Account Type, Client Account or Lead Time; Home with a place word (\"City (Home)\") is an address. Every word of the column header must also be a recognised work attribute (site, team, skill, shift, queue, tenure, grade, wave, campaign, vendor, code, id, name, start, end and similar; the full list is on the settings card), so an unusual header such as \"Advisor Alias\" or \"Postal Code\" is refused even if no rule names it; planners still see it. A column saved earlier that falls under these rules is no longer shown. Example: a headcount file has the columns BRID, Full Name, Journey, Site, Team and Payroll ID. A viewer sees Journey and Site; after an administrator adds Team, the viewer also sees Team; BRID, Full Name and Payroll ID stay hidden. In an added column, a value that reads as an address, postcode, e-mail or phone number is still hidden from viewers.",
      "Names of colleagues: people may choose their display name (profile menu), but history, approvals and activity show it with a small \"renamed\" marker when it differs from the name on your work account; hover over or tab to the marker to see the sign-in name. Example: Sam Patel renames themselves \"Plans team\"; their approvals show \"Plans team [renamed]\" with \"Name from sign-in: Sam Patel\". E-mail addresses are never shown as a colleague's name to viewers.",
      "Planner: everything a Viewer can do, plus create/edit plans and upload business-area data (volumes, FTE demand, budgets, attrition, team settings and holidays), for the business areas granted.",
      "Admin: everything a Planner can do, plus delete any plan and approve/reject plans (not ones they submitted). A business-area admin can tag scopes of their own business area with dimension values.",
      "System administrator (Admin for all business areas): the only role that can change organisation-wide data: the shift schedule, headcount file, new-hire register, global or location settings and holidays, organisation-wide shrinkage, attrition and volume uploads, and the list of plan dimensions. Other people see these controls disabled with a note.",
      "Costs (Settings › Cost, Operational Dashboard › Cost, close-the-gap, cost in compare, roll-ups and exports): planners and admins of the plan's business area only; viewers and recruiters never see them. Organisation-wide and site costs, the reporting currency and conversion rates: system administrator; business-area costs: a planner in that business area."
    ]
  },
  {
    id: "duplicate-uploads",
    title: "Duplicate Uploads",
    bullets: [
      "Headcount: Replace keeps only the people in the file. Append (also for a push or scheduled feed) changes or adds the people in the file, matched by BRID, and keeps everyone else, leavers included. The same BRID twice in one file is refused.",
      "Volume, billable and FTE demand: Replace deletes that series for the scope first; Append changes only the dates in the file (for volume and billable, only the columns in the file). The same period twice in one file is refused, except the hour repeated when the clocks go back.",
      "Shift schedule: Replace keeps only the file. Append adds new people and new dates, matched by BRID; a date that is already there takes the file's shift, and all other dates stay. The same BRID twice in one file is refused.",
      "A plan's Employee Roster: added or updated by BRID within the plan.",
      "Shrinkage (raw files): a plain number in an hours column is always hours (0.5 is 30 minutes). Replace existing replaces only the weeks and teams in the file; Append adds the file's hours to the stored ones, so never append the same file twice. A push or feed set to Add / update rows replaces the weeks in the file and keeps the others. Attrition: the weeks in the file replace the same weeks of the same business area; every other week is always kept, so past weeks and months can be audited. Budget: Replace deletes the scope's saved budget and keeps only the file; Append updates the weeks in the file and adds new ones. Hiring results: Replace does the same for every plan named in the file; Append updates by class.",
      "Plan names: two plans of a business area cannot have the same name (names already used twice stay as they are). Save As copies the hiring results too."
    ]
  },
  {
    id: "troubleshooting",
    title: "Troubleshooting",
    bullets: [
      "If KPIs do not reflect uploads, ensure saves are complete and labels match.",
      "Effective settings: refresh and re-run for target dates to pick the correct version.",
      "Role errors on save: verify Admin/Planner permissions."
    ]
  },
  {
    id: "security",
    title: "Security and Data Access",
    bullets: [
      "You sign in with your work account (single sign-on with multi-factor authentication). Access tokens stay in browser memory only. When the sign-in cannot be renewed by itself, a bar warns about five minutes before it ends: save your work, then sign in again.",
      "Your access comes from your work account: Viewer (read), Planner (create and edit), Admin (delete any plan, approve, manage dimensions). Roles can be granted for all business areas or for specific ones.",
      "The database enforces row-level security: you only ever see plans for business areas you are assigned to, and only this company's data.",
      "Plans that become history are locked; making a plan current when its scope already has one asks for confirmation first. Every change is recorded in an append-only audit trail.",
      "Exports are protected against spreadsheet formula injection."
    ]
  }

];

function matches(section: Section, q: string): boolean {
  if (!q) return true;
  const hay = [section.title, section.body || "", ...(section.bullets || [])]
    .join(" ")
    .toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((term) => hay.includes(term));
}

function smoothScrollTo(id: string) {
  const el = document.getElementById(id);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "start" });
  } else {
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

export default function HelpContent() {
  // A link to one topic ("/help#..."): the topics are not there yet when the browser looks.
  useEffect(() => {
    const id = decodeURIComponent(window.location.hash.slice(1));
    if (id) document.getElementById(id)?.scrollIntoView({ block: "start" });
  }, []);
  const [query, setQuery] = useState("");
  const [showTop, setShowTop] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    const onScroll = () => setShowTop(window.scrollY > 400);
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  // Focus the search field when the magnifying-glass reveals the bar.
  useEffect(() => {
    if (!searchOpen) return;
    const t = window.setTimeout(() => inputRef.current?.focus(), 120);
    return () => window.clearTimeout(t);
  }, [searchOpen]);

  const visible = useMemo(() => sections.filter((s) => matches(s, query)), [query]);

  const onNav = (e: MouseEvent, id: string) => {
    e.preventDefault();
    smoothScrollTo(id);
  };

  return (
    <div id="top" className="help-root">
      <div className="help-header">
        <h1>Help &amp; Documentation</h1>
        <div className={`help-search-wrap ${searchOpen ? "open" : ""}`}>
          <button
            type="button"
            className="help-search-btn"
            aria-label={searchOpen ? "Hide search" : "Search help"}
            aria-expanded={searchOpen}
            onClick={() =>
              setSearchOpen((prev) => {
                const next = !prev;
                if (!next) setQuery("");
                return next;
              })
            }
          >
            🔍
          </button>
          <div className="help-search-panel">
            <input
              ref={inputRef}
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search help… (e.g. Erlang, backlog, shrinkage)"
              aria-label="Search help"
            />
          </div>
        </div>
      </div>

      <section className="help-card">
        <h2>Table of Contents</h2>
        {visible.length ? (
          <ul className="help-toc">
            {visible.map((item) => (
              <li key={item.id}>
                <a href={`#${item.id}`} onClick={(e) => onNav(e, item.id)}>
                  {item.title}
                </a>
              </li>
            ))}
          </ul>
        ) : (
          <p>No topics match “{query}”.</p>
        )}
      </section>

      {visible.map((section) => (
        <section key={section.id} id={section.id} className="help-card">
          <h2>{section.title}</h2>
          {section.body ? <p>{section.body}</p> : null}
          {section.bullets ? (
            <ul>
              {section.bullets.map((bullet) => (
                <li key={bullet}>{bullet}</li>
              ))}
            </ul>
          ) : null}
        </section>
      ))}

      {showTop ? (
        <button
          type="button"
          className="help-fab"
          aria-label="Back to top"
          onClick={() => smoothScrollTo("top")}
        >
          ↑ Top
        </button>
      ) : null}
    </div>
  );
}
