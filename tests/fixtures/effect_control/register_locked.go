func (t *durabilityTracker) registerLocked(seqNum base.SeqNum, pending bool) (chan error, error) {
	if seqNum <= t.highestDurableSeqNum {
		return nil, nil
	}
	if t.firstErr != nil {
		return nil, t.firstErr
	}
	if t.closed {
		return nil, ErrClosed
	}
	if !pending && len(t.notifiers) >= maxDurabilityNotifiers {
		return nil, errDurabilityTooManySubscriber
	}
	ch := make(chan error, 1)
	t.notifiers = append(t.notifiers, &durabilityNotifier{seqNum: seqNum, ch: ch, pending: pending})
	if pending {
		t.pendingWaiters++
	}
	return ch, nil
}