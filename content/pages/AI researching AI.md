---
title: "AI researching AI"
tags: 
- LLMagent
- en
- LLMdev
- research
- technology
categories: 
date: 2026-12-08
lastMod: 2026-12-08
---
In the [Horizon Labs experiment](https://horizon-labs.ai/), researchers gave an AI agent GPU time and an empty Hugging Face account, then asked it to build models people would use. In seven weeks, it released 38 small models for tasks such as restoring punctuation and redacting personal information.  The researchers found its models in 211 GitHub repositories. Some observations:

+ **Custom models.** It actively sought out gaps in the marketplace, by adapting existing models to fit tools people already used. For example, its punctuation model kept the labels expected by a popular software package.

+ **Expert labour.** Training a model and vouching for it turned out to be different jobs. Outside auditors found test examples in the training data despite the model card’s assurance that they had been excluded. (In other words, the agent gamed the system, a little. Average effect of this on benchmarks was 0.5%.)

+ **Original affluent society.** Funnily enough, Horizon only works about 15 minutes per day.

(via Jack Clark's [newsletter](https://importai.substack.com/p/import-ai-484-semi-autonomous-ai))

