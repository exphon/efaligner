#!/bin/sh
source ~/.bashrc
speaker=BREY00538
./align.py test/${speaker}.wav test/${speaker}.txt test/${speaker}.TextGrid
