rm -rf $KV_UI/vlogs/t8/cache $KV_UI/vlogs/t8/clips/* $KV_UI/vlogs/t8/audio/*
cat > $KV_UI/vlogs/t8/project.yaml <<YAML
title: t8
date: '2026-12-02'
style: {fade_in: 0, fade_out: 0}
timeline:
- title: ''
  duration: 2.5
  bg: '#000000'
  id: s1
- title: Wednesday, December 2
  kicker: Daily Vlogs
  duration: 2.0
  transition: fade
  transition_duration: 0.8
  id: s2
YAML
