---
name: tdd
description: Test-first development for new behavior and bug fixes (apps, libraries, scripts). Use when building a feature or fixing a bug test-first, or when the user mentions red-green or tests.
---

# Test-Driven Development

Adapted from Matt Pocock's `tdd` skill (MIT, see NOTICE.md in this folder). State the seams you will test in one line and proceed; only stop to ask if the choice is genuinely ambiguous.

## Core idea
Red, then green. Write the failing test first, then only enough code to pass it. One slice at a time: one test, one minimal change, repeat. No speculative features. Refactoring is a separate step after green.

## What a good test is
It checks behavior through the public interface, reads like a spec, and survives refactors. Public seams are what a user or caller can see: command output, an API reply, a saved file.

## Anti-patterns
- Implementation-coupled: mocks internal parts or checks private state. Tell: the test breaks on a refactor with no behavior change.
- Tautological: the expected value is computed the way the code computes it. Use a known literal, a worked example or a recorded real reply.
- Mock drift: a fake returns something the real thing never would. Source fakes from recorded replies or docs, never from assumption. A pass against a fake does not prove the real thing works.
- Horizontal slicing: all tests first, then all code. Work in vertical slices.

## Mocking
Mock only at system boundaries (hardware links, network, time, randomness). Do not mock your own modules. Pass dependencies in instead of creating them inside, so they can be swapped.

## Rules of the loop
1. Name the seam in one line.
2. Write one failing test; run it; show it red.
3. Smallest change to make it green; run it; show it green.
4. Repeat. Before claiming done, run the full suite fresh and read the output.
