public class Account {
	public int balance;
	public int OVERDRAFT_LIMIT;
	public int DAILY_LIMIT;
	public int HOURLY_LIMIT;
	public int withdrawDaily;
	public int withdrawHourly;

/*@
	@ normal_behavior
	@ requires true;
	@ ensures (\result == false ==> balance == \old(balance)) && (\result == true ==> balance == \old(balance) + x);
	@ assignable balance;
	@*/
	public boolean update(int x) {
		int newBalance = balance + x;
		if (newBalance < OVERDRAFT_LIMIT) {
			return false;
		}
		balance = newBalance;
		return true;
	}

/*@
    @ public normal_behavior
    @ requires true;
    @ ensures (\result == false ==> balance == \old(balance)) && (\result == true ==> balance == \old(balance) + -x) && balance >= OVERDRAFT_LIMIT;
    @ assignable balance;
    @*/
	public boolean undoUpdate(int x) {
		int newBalance = balance - x;
		if (newBalance < OVERDRAFT_LIMIT) {
			return false;
		}
		balance = newBalance;
		return true;
	}

	public boolean original_update(int x) {
		return update(x);
	}

	public boolean original_undoUpdate(int x) {
		return undoUpdate(x);
	}
}
